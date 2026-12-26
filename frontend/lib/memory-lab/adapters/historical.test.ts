import { cpSync, mkdtempSync, readFileSync, appendFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { buildHistorical, loadHistorical } from "./historical";

const DATA = path.join(__dirname, "../data");
const json = (name: string) => JSON.parse(readFileSync(path.join(DATA, name), "utf8"));
const FILES: Record<string, string> = {
  "r2-first": "round2-first-run.json", "r2-corrected": "round2-final-corrected.json", "r2-final": "round2-final-r2.json",
  "r3-first": "round3-first-run.json", "r3-verified": "round3-final-verified.json", "r3-final": "round3-final-r3.json",
  "r4-first": "round4-first-r4-locked.json",
};
const all = loadHistorical();
const challengeRuns = all.runs.filter((r) => r.format === "challenge-result@1");
const casesOf = (id: string) => all.cases.filter((c) => c.runId === id);

describe("historical data", () => {
  it("loads every run with unique ids and refuses nothing", () => {
    expect(all.notes.filter((n) => /refused|could not|add up/.test(n))).toEqual([]);
    expect(challengeRuns).toHaveLength(42);
    expect(all.runs.filter((r) => r.format === "config-matrix@1")).toHaveLength(6);
    expect(all.runs.filter((r) => r.format === "unified-csv@1")).toHaveLength(2);
    expect(new Set(all.cases.map((c) => c.id)).size).toBe(all.cases.length);
    expect(all.runs.find((r) => r.id === "r3-final.single-single")?.name).toBe("Round 3, latest (one writer, instant)");
  });

  it("matches each file's own summary for EVERY run", () => {
    for (const run of challengeRuns) {
      const [prefix, mode] = run.id.split(".");
      const s = json(FILES[prefix])[mode.replace("-", "/")].summary;
      const cases = casesOf(run.id);
      const sum = (f: (i: (typeof cases)[number]) => number) => cases.reduce((n, c) => n + f(c), 0);
      expect([run.id, cases.length]).toEqual([run.id, s.cases]);
      expect([run.id, sum((c) => c.correct!)]).toEqual([run.id, s.correct]);
      expect([run.id, sum((c) => c.expectedCount!)]).toEqual([run.id, s.expected]);
      expect([run.id, sum((c) => c.usage.calls!)]).toEqual([run.id, s.calls]);
      expect([run.id, sum((c) => c.usage.tokens.input!)]).toEqual([run.id, s.input_tokens]);
      expect([run.id, sum((c) => c.usage.tokens.output!)]).toEqual([run.id, s.output_tokens]);
      if (s.clean_cases !== undefined) expect([run.id, sum((c) => +(c.grade === "passed"))]).toEqual([run.id, s.clean_cases]);
      for (const [kind, count] of Object.entries(s.problems)) {
        expect([run.id, kind, sum((c) => c.problems.filter((p) => p.kind === kind).length)]).toEqual([run.id, kind, count]);
      }
      for (const [category, [correct, expected]] of Object.entries(s.categories) as [string, number[]][]) {
        const key = category as "semantic";
        expect([sum((c) => c.categories[key]?.correct ?? 0), sum((c) => c.categories[key]?.expected ?? 0)]).toEqual([correct, expected]);
      }
      for (const [language, [correct, expected]] of Object.entries(s.languages ?? {}) as [string, number[]][]) {
        const mine = cases.filter((c) => c.language === (language === "tanglish" ? "ta-en" : language));
        expect([mine.reduce((n, c) => n + c.correct!, 0), mine.reduce((n, c) => n + c.expectedCount!, 0)]).toEqual([correct, expected]);
      }
    }
  });

  it("gives the same questions the same fingerprint across files and modes", () => {
    const prints = (round: string) => new Set(challengeRuns.filter((r) => r.id.startsWith(round)).map((r) => r.datasetFingerprint));
    expect(prints("r2-").size).toBe(1);
    expect(prints("r3-").size).toBe(1);
    expect(new Set(["r2-", "r3-", "r4-"].flatMap((p) => Array.from(prints(p)))).size).toBe(3);
    expect(challengeRuns.find((r) => r.id.startsWith("r2-first"))?.scoring).toBe("challenge-score-uncorrected");
  });

  it("maps tenants from the challenge domain and keeps Tamil text byte for byte", () => {
    const source = json("round2_challenge.json").cases;
    for (const item of casesOf("r2-final.single-single")) {
      const input = source.find((c: { id: string }) => c.id === item.title);
      expect(item.scope.tenantId).toBe({ kelir: "kelir", jothidar: "astrotamil" }[input.domain as "kelir"] ?? "shared");
      expect(item.messages!.map((m) => m.content)).toEqual(input.messages.map((m: { content: string }) => m.content));
      expect(item.memories!.every((m) => m.status === "proposed" && m.category === null)).toBe(true);
    }
    expect(casesOf("r2-final.single-single").some((c) => c.messages!.some((m) => /[\u0B80-\u0BFF]/.test(m.content)))).toBe(true);
  });

  it("has domains but no conversations for round 4", () => {
    const cases = casesOf("r4-first.single-single");
    expect(cases.some((c) => c.scope.tenantId === "astrotamil")).toBe(true);
    expect(cases.every((c) => c.messages === null && c.expected === null && c.memories === null)).toBe(true);
  });

  it("diagnoses only failing cases of the verified round 3 run", () => {
    const attributed = all.cases.filter((c) => c.attribution && !c.runId.startsWith("hist-"));
    expect(attributed.every((c) => c.runId.startsWith("r3-verified.") && c.grade !== "passed")).toBe(true);
    expect(casesOf("r3-verified.single-single").filter((c) => c.attribution)).toHaveLength(27);
    const differs = casesOf("r3-verified.specialised-single").find((c) => c.title === "r3-en-08");
    expect(differs?.attribution).toBeNull();
  });

  it("never claims a reply stage or writer passed in a challenge run", () => {
    for (const c of all.cases.filter((x) => x.runId.startsWith("r3-"))) {
      const status = Object.fromEntries(c.caseStages.map((s) => [s.stage, s.status]));
      expect([status.writer, status.final_reply, c.caseStages.length]).toEqual(["not_instrumented", "not_applicable", 16]);
    }
  });

  it("refuses a file whose hash changed", () => {
    const dir = mkdtempSync(path.join(os.tmpdir(), "memlab-"));
    cpSync(DATA, dir, { recursive: true });
    appendFileSync(path.join(dir, "unified-cases.csv"), "\n");
    const built = buildHistorical(dir);
    expect(built.notes.some((n) => n.startsWith("unified-cases.csv was refused"))).toBe(true);
    expect(built.runs.some((r) => r.id.startsWith("hist-51."))).toBe(false);
  });
});
