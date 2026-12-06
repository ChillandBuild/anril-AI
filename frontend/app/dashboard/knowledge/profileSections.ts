import { wordCount as countWords } from "./descriptionDiff";

export interface ProfileSection {
  key: string;
  heading: string;
  label: string;
  hint: string;
  word_limit: number;
  text: string;
  words: number;
}

export interface ProfileResponse {
  sections: ProfileSection[];
  other: string;
  total_words: number;
  hard_limit: number;
  is_structured: boolean;
  /** Labels of the sections whose heading is absent from the saved text. */
  missing: string[];
  /** The starter text: the eight headings, each followed by an empty line. */
  template: string;
  /** Old heading wording -> section key (e.g. "GREETINGS AND CLOSINGS" -> "voice"). */
  aliases: Record<string, string>;
}

export type SectionState = "ok" | "over";

// Section order as they appear in the UI
export const SECTION_KEYS_ORDERED = [
  "about",
  "how_to_buy",
  "who",
  "voice",
  "job",
  "never",
  "hours_contact",
  "handover",
] as const;

// Key of the section that holds the "when Anril brings in your team" wording.
export const HANDOVER_SECTION_KEY = "handover";

// Fallback help text for the two newest sections, used when the server sends no hint.
export const SECTION_HELP_FALLBACK: Record<string, string> = {
  hours_contact: "Mon–Sat 10am–7pm. Call 98xxxxxx10.",
  handover: "Our team will call you within 30 minutes.",
};

export function wordCount(text: string): number {
  return countWords(text);
}

export function totalWords(sections: Record<string, string>, other: string): number {
  let total = countWords(other);
  for (const text of Object.values(sections)) {
    total += countWords(text);
  }
  return total;
}

export function sectionState(words: number, limit: number): SectionState {
  return words > limit ? "over" : "ok";
}

// The whole Profile may be at most this many words (the server enforces it too).
export const PROFILE_WORD_LIMIT = 1000;

function normalizeHeading(line: string): string {
  return line.trim().replace(/:$/, "").toUpperCase();
}

function headingKeyFor(
  line: string,
  headings: Record<string, string>,
  aliases: Record<string, string>,
): string | null {
  const n = normalizeHeading(line);
  return headings[n] ?? aliases[n] ?? null;
}

/** Section key -> words under that heading, split the way the server's parser does. */
export function sectionWordCounts(
  text: string,
  sections: Pick<ProfileSection, "key" | "heading">[],
  aliases: Record<string, string> = {},
): { present: Set<string>; words: Record<string, number> } {
  const headings: Record<string, string> = {};
  for (const s of sections) headings[s.heading.toUpperCase()] = s.key;
  const present = new Set<string>();
  const words: Record<string, number> = {};
  let current: string | null = null;
  for (const line of text.split("\n")) {
    const key = headingKeyFor(line, headings, aliases);
    if (key) {
      current = key;
      present.add(key);
    } else if (/^[A-Z][A-Z0-9 &/'()-]{2,}:?$/.test(line.trim())) {
      // An unknown all-caps heading ends the section above it.
      current = null;
    } else if (current) {
      words[current] = (words[current] ?? 0) + countWords(line);
    }
  }
  return { present, words };
}

/** Labels of the sections whose heading is missing from the text, in section order. */
export function missingLabels(
  text: string,
  sections: Pick<ProfileSection, "key" | "heading" | "label">[],
  aliases: Record<string, string> = {},
): string[] {
  const { present } = sectionWordCounts(text, sections, aliases);
  return sections.filter((s) => !present.has(s.key)).map((s) => s.label);
}
