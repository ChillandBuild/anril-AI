// A browser copy of the paste parser in backend/app/services/situations.py (parse_paste),
// used only for the live "12 cards found, 1 problem" line while someone pastes. The server's
// POST /situations/parse stays the authority; Save always goes through it.

export const MAX_WHEN = 160;
export const MAX_DO = 800;
/** Total characters of all cards below which every card goes into every reply. */
export const ALL_IN_CHARS = 2500;
/** Per-card framing counted in the total, same as the server (_CARD_OVERHEAD). */
export const CARD_OVERHEAD = 12;

export interface ParsedCard {
  when: string;
  do: string;
}

export interface ParseProblem {
  block: number | null;
  text: string;
  error: string;
}

export interface ParseResult {
  cards: ParsedCard[];
  problems: ParseProblem[];
}

const PROBLEM_TEXT_MAX = 300;
const LABEL = /^\s*[-*•]?\s*\**\s*(when|do)\s*\**\s*[:：]\s*\**\s*(.*)$/i;

function squash(text: string | null | undefined): string {
  return (text ?? "").replace(/\s+/g, " ").trim();
}

function splitBlocks(text: string): string[][] {
  const blocks: string[][] = [];
  let current: string[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (line) current.push(line);
    else if (current.length) {
      blocks.push(current);
      current = [];
    }
  }
  if (current.length) blocks.push(current);
  return blocks;
}

type Fields = { when: string | null; do: string | null };

function blockCards(lines: string[]): Fields[] {
  const cards: Fields[] = [];
  let current: Fields | null = null;
  let field: "when" | "do" | null = null;
  for (const line of lines) {
    const m = LABEL.exec(line);
    if (m) {
      field = m[1].toLowerCase() as "when" | "do";
      if (current === null || current[field] !== null) {
        current = { when: null, do: null };
        cards.push(current);
      }
      current[field] = m[2].trim();
    } else if (current !== null && field !== null) {
      current[field] = squash(`${current[field]} ${line}`);
    } else if (current === null) {
      current = { when: null, do: null };
      cards.push(current);
    }
  }
  return cards;
}

export function parsePaste(text: string): ParseResult {
  const cards: ParsedCard[] = [];
  const problems: ParseProblem[] = [];
  const clean = (text || "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .replace(/[“”]/g, '"')
    .replace(/[‘’]/g, "'");
  splitBlocks(clean).forEach((lines, index) => {
    const raw = lines.join("\n").slice(0, PROBLEM_TEXT_MAX);
    for (const fields of blockCards(lines)) {
      const when = squash(fields.when);
      const doText = squash(fields.do);
      const errors: string[] = [];
      if (fields.when === null && fields.do === null) errors.push("This block has no WHEN: and DO: lines.");
      else if (fields.do === null) errors.push("This block has no DO: line.");
      else if (fields.when === null) errors.push("This block has no WHEN: line.");
      else {
        if (!when) errors.push("WHEN is empty.");
        else if (when.length > MAX_WHEN) errors.push(`WHEN is ${when.length} characters; the most is ${MAX_WHEN}.`);
        if (!doText) errors.push("DO is empty.");
        else if (doText.length > MAX_DO) errors.push(`DO is ${doText.length} characters; the most is ${MAX_DO}.`);
      }
      if (errors.length) problems.push({ block: index + 1, text: raw, error: errors.join(" ") });
      else cards.push({ when, do: doText });
    }
  });
  return { cards, problems };
}

/** "12 cards found, 1 problem" (empty before anything is pasted). */
export function previewLine(result: ParseResult): string {
  if (!result.cards.length && !result.problems.length) return "";
  const c = result.cards.length;
  const p = result.problems.length;
  return `${c} ${c === 1 ? "card" : "cards"} found, ${p} ${p === 1 ? "problem" : "problems"}`;
}

/** The usage meter's words: how the cards' total length decides what goes into a reply. */
export function usageText(totalChars: number, allIn: boolean): string {
  const n = totalChars.toLocaleString("en-US");
  return allIn
    ? `${n} / ${ALL_IN_CHARS.toLocaleString("en-US")} characters — all cards go into every reply`
    : `${n} characters — the 3 best-matching cards go into each reply`;
}

/**
 * After a partial save: the pasted text cut down to the blocks that were not saved, so pressing Save
 * again never re-sends (and re-versions) the good ones. A problem the server found by block number
 * keeps that block as pasted; one without a number (a save error) is matched by its WHEN line.
 */
export function remainingText(text: string, problems: readonly ParseProblem[]): string {
  const blocks = splitBlocks((text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n")).map((lines) => lines.join("\n"));
  const keep = new Set<number>();
  const extra: string[] = [];
  for (const p of problems) {
    if (p.block !== null && p.block >= 1 && p.block <= blocks.length) {
      keep.add(p.block - 1);
      continue;
    }
    const firstLine = squash(p.text.split("\n")[0]).toLowerCase();
    const at = firstLine ? blocks.findIndex((b) => squash(b).toLowerCase().includes(firstLine)) : -1;
    if (at >= 0) keep.add(at);
    else extra.push(p.text);
  }
  return [...blocks.filter((_, i) => keep.has(i)), ...extra].join("\n\n");
}

/** A customer's own message as a WHEN: squashed and cut to MAX_WHEN at a word boundary (mirror of situations.clip_when). */
export function clipWhen(text: string): string {
  const t = squash(text);
  if (t.length <= MAX_WHEN) return t;
  let cut = t.slice(0, MAX_WHEN);
  if (t[MAX_WHEN] !== " " && cut.includes(" ")) cut = cut.slice(0, cut.lastIndexOf(" "));
  return cut.trimEnd();
}

export const WHEN_CLIPPED_NOTE = "Only the first 160 characters are saved as the WHEN.";

/** The all-in total after saving these cards: what is saved already, plus WHEN + DO + framing for each new card (same sum as the server). */
export function pasteTotalChars(savedTotal: number, cards: readonly ParsedCard[]): number {
  return savedTotal + cards.reduce((sum, c) => sum + c.when.length + c.do.length + CARD_OVERHEAD, 0);
}

/** Shown under the paste box when saving would push the total past the all-in limit; null otherwise. */
export function pasteWarning(savedTotal: number, cards: readonly ParsedCard[]): string | null {
  if (cards.length === 0) return null;
  const total = pasteTotalChars(savedTotal, cards);
  if (total <= ALL_IN_CHARS) return null;
  return `These cards bring your total to ${total.toLocaleString("en-US")} characters. Above ${ALL_IN_CHARS.toLocaleString("en-US")}, each reply gets only the 3 cards that best match the customer's message.`;
}
