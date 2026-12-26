// SERVER ONLY: uses node fs. Never import this from a client component or from ./index.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";
import type { EvalCase, EvalRun } from "../contract";
import { readModeDiffs, readStageDiagnosis } from "./diagnosis";
import { safeJson } from "./guard";
import { parseArtifact } from "./index";

export interface Historical {
  runs: EvalRun[];
  cases: EvalCase[];
  notes: string[];
}

interface Entry {
  file: string;
  id: string;
  label: string;
  dataset: string;
  sequence: number | null;
  challenge?: string;
  domains?: string;
  scoring?: string;
}

const R2 = "Round 2 challenge", R3 = "Round 3 challenge", R4 = "Round 4 challenge";
const R2C = "round2_challenge.json", R3C = "round3_challenge.json";

const RUN_FILES: readonly Entry[] = [
  { file: "round2-first-run.json", id: "r2-first", label: "Round 2, first run (uncorrected scorer)", dataset: R2, sequence: 1,
    challenge: R2C, scoring: "challenge-score-uncorrected" },
  { file: "round2-final-corrected.json", id: "r2-corrected", label: "Round 2, corrected", dataset: R2, sequence: 2, challenge: R2C },
  { file: "round2-final-r2.json", id: "r2-final", label: "Round 2, latest", dataset: R2, sequence: 3, challenge: R2C },
  { file: "round3-first-run.json", id: "r3-first", label: "Round 3, first run", dataset: R3, sequence: 1, challenge: R3C },
  { file: "round3-final-verified.json", id: "r3-verified", label: "Round 3, verified", dataset: R3, sequence: 2, challenge: R3C },
  { file: "round3-final-r3.json", id: "r3-final", label: "Round 3, latest", dataset: R3, sequence: 3, challenge: R3C },
  { file: "round4-first-r4-locked.json", id: "r4-first", label: "Round 4, first locked run", dataset: R4, sequence: 1,
    domains: "round4-domains.json" },
  { file: "round2-config-matrix.json", id: "r2-matrix", label: "Round 2 configuration matrix", dataset: "Configuration matrix", sequence: null },
  { file: "unified-cases.csv", id: "hist-51", label: "Older 51 checks (real model)", dataset: "Older 51 checks", sequence: null },
  { file: "unified-synthetic-cases.csv", id: "hist-51-synthetic", label: "Older checks (synthetic)", dataset: "Older synthetic checks", sequence: null },
];
const DIAGNOSIS = "round3-stage-diagnosis.json";
const DIAGNOSED_RUN = "r3-verified";

const WRITER: Record<string, string> = { single: "one writer", specialised: "specialised writers" };
const TIMING: Record<string, string> = { single: "instant", batch: "batched", hybrid: "hybrid" };

export function buildHistorical(dir: string): Historical {
  const out: Historical = { runs: [], cases: [], notes: [] };
  const sources = new Map(
    (safeJson(readFileSync(path.join(dir, "SOURCES.json"), "utf8")) as { file: string; sourcePath: string; sha256: string }[])
      .map((s) => [s.file, s]),
  );
  const read = (name: string): { text: string; sha256: string; sourcePath: string } | null => {
    const source = sources.get(name);
    try {
      const bytes = readFileSync(path.join(dir, name));
      const sha256 = createHash("sha256").update(bytes).digest("hex");
      if (source && source.sha256 === sha256) return { text: bytes.toString("utf8"), sha256, sourcePath: source.sourcePath };
      out.notes.push(`${name} was refused: it does not match the hash recorded in SOURCES.json.`);
    } catch {
      out.notes.push(`${name} could not be read.`);
    }
    return null;
  };
  const readJson = (name: string | undefined): unknown => {
    const found = name ? read(name) : null;
    return found ? safeJson(found.text) : undefined;
  };

  for (const entry of RUN_FILES) {
    const file = read(entry.file);
    if (!file) continue;
    const parsed = parseArtifact(file.text, {
      fileName: entry.id + path.extname(entry.file), path: file.sourcePath, sha256: file.sha256, kind: "historical_artifact",
      challenge: readJson(entry.challenge), domains: readJson(entry.domains) as Record<string, string> | undefined,
    });
    if (!parsed.ok) {
      out.notes.push(`${entry.file}: ${parsed.errors.join("; ")}`);
      continue;
    }
    for (const run of parsed.runs) {
      const [mode, timing] = [run.configuration.writerMode, run.configuration.extractionTiming];
      const detail = mode ? ` (${WRITER[mode] ?? mode}, ${TIMING[timing] ?? timing})`
        : timing ? ` (${run.engine === "mem0_oss" ? "Mem0 coordinator" : "Ninai"}, ${TIMING[timing] ?? timing})` : "";
      out.runs.push({ ...run, name: entry.label + detail, dataset: entry.dataset, sequence: entry.sequence,
        scoring: entry.scoring ?? run.scoring });
    }
    out.cases.push(...parsed.cases);
    out.notes.push(...parsed.notes.map((n) => `${entry.label}: ${n}`));
  }

  const diagnosis = readJson(DIAGNOSIS);
  if (diagnosis !== undefined) {
    const byCase = new Map(Object.entries(readStageDiagnosis(diagnosis)));
    const diffs = new Map(Object.entries(readModeDiffs(diagnosis)));
    out.cases = out.cases.map((c) => {
      if (!c.runId.startsWith(`${DIAGNOSED_RUN}.`) || c.grade === "passed") return c;
      // Written about single/single; a mode that differs on this case is not covered.
      const mode = c.runId.slice(DIAGNOSED_RUN.length + 1).replace("-", "/");
      if (diffs.get(mode)?.includes(c.title)) return c;
      return { ...c, attribution: byCase.get(c.title) ?? null };
    });
  }
  return out;
}

let cache: Historical | null = null;

export function loadHistorical(): Historical {
  cache ??= buildHistorical(path.join(process.cwd(), "lib/memory-lab/data"));
  return cache;
}
