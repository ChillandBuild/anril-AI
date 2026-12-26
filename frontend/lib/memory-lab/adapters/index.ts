// Browser-safe entry point. Never import historical.ts here: it reads the disk.
import { BadInput, safeJson } from "./guard";
import { challengeFormat } from "./challenge";
import { CSV_HEADER, csvFormat } from "./csv";
import { diagnosisFormat } from "./diagnosis";
import { examFormat } from "./exam";
import { gradesFormat, memoryTraceFormat } from "./grades";
import { legacyLedgerFormat, lunaLedgerFormat, spendLedgerFormat } from "./ledger";
import { matrixFormat } from "./matrix";
import type { Format, ImportMeta_, ParsedArtifact } from "./types";

export type { ParsedArtifact, ImportMeta_, Format } from "./types";
export { readStageDiagnosis } from "./diagnosis";

export const MAX_IMPORT_BYTES = 5_000_000;
export const FORMATS: Format[] = [
  challengeFormat, csvFormat, matrixFormat, diagnosisFormat, spendLedgerFormat, legacyLedgerFormat, lunaLedgerFormat,
  gradesFormat, memoryTraceFormat, examFormat,
];

const reject = (message: string): ParsedArtifact => ({ ok: false, errors: [message] });

export function parseArtifact(text: string, meta: ImportMeta_): ParsedArtifact {
  try {
    if (typeof text !== "string") return reject("file: expected text");
    if (text.length > MAX_IMPORT_BYTES || new TextEncoder().encode(text).length > MAX_IMPORT_BYTES) {
      return reject(`file: larger than ${MAX_IMPORT_BYTES} bytes`);
    }
    const body = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
    let value: unknown = body;
    if (!body.startsWith(CSV_HEADER)) {
      try {
        value = safeJson(body);
      } catch (error) {
        if (error instanceof BadInput) throw error;
        return reject(`file: not valid JSON (a text report saved as .json, or a truncated file?).`);
      }
    }
    const format = FORMATS.find((f) => f.detect(value));
    if (!format) return reject("file: this is not a format Memory Lab can import");
    const parsed = format.parse(value, meta);
    return { ok: true, format: `${format.id}@${format.version}`, ...parsed };
  } catch (error) {
    return reject(error instanceof BadInput ? error.message : "file: could not be read (unexpected structure)");
  }
}
