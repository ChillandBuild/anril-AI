// config-matrix@1: {"<letter>/<engine>/<timing>": pipeline counts}. Scripted writer, shared tenant.
import type { Engine, EvalCase } from "../contract";
import { emptyCase, fail, has, isObj, makeRun, MAX_CASES, num, obj, SHARED, stem } from "./guard";
import type { Format, Parsed } from "./types";

const ENGINES: Record<string, Engine> = { ninai: "ninai", mem0_oss: "mem0_oss" };
const KEY = /^[A-Za-z0-9]+\/(ninai|mem0_oss)\/[a-z]+$/;
const COUNTS = ["correct", "expected", "live", "outcomes", "unresolved", "ok", "records", "calls", "tin", "tout"];

export const matrixFormat: Format = {
  id: "config-matrix",
  version: 1,
  label: "Configuration matrix counts",
  detect(value) {
    if (!isObj(value)) return false;
    const keys = Object.keys(value);
    return keys.length > 0 && keys.every((k) => KEY.test(k));
  },
  parse(value, meta): Parsed {
    const entries = Object.entries(obj(value, "file"));
    if (entries.length > MAX_CASES) fail("file", `more than ${MAX_CASES} cases`);
    const groups = new Map<string, EvalCase[]>();
    const out: Parsed = { runs: [], cases: [], operations: [], notes: [] };
    let unpriced = 0;
    for (const [key, raw] of entries) {
      const v = obj(raw, key);
      const [letter, engine, timing] = key.split("/");
      if (!has(ENGINES, engine)) fail(key, "unknown engine");
      const n = Object.fromEntries(COUNTS.map((c) => [c, num(v[c], `${key}.${c}`)]));
      const runId = `${stem(meta.fileName)}.${engine}-${timing}`;
      const item = emptyCase({
        id: `${runId}:${letter}`, runId, scope: { ...SHARED }, language: "mixed", engine: ENGINES[engine], title: letter,
      });
      item.chatSource = "test_set";
      item.correct = n.correct;
      item.expectedCount = n.expected;
      const hasUnpriced = Object.keys(obj(v.unpriced_calls, `${key}.unpriced_calls`)).length > 0;
      if (hasUnpriced) unpriced++;
      item.usage = {
        calls: n.calls, tokens: { input: n.tin, output: n.tout, cached: null },
        costInr: hasUnpriced || v.priced_inr === undefined ? null : num(v.priced_inr, `${key}.priced_inr`),
        latencyMs: null,
      };
      groups.set(runId, [...(groups.get(runId) ?? []), item]);
    }
    for (const [runId, cases] of Array.from(groups)) {
      const engine = cases[0].engine;
      const mem0 = engine === "mem0_oss";
      const timing = runId.slice(runId.lastIndexOf("-") + 1);
      out.runs.push(makeRun(
        {
          id: runId, name: `${meta.fileName} ${engine} ${timing}`, dataset: stem(meta.fileName),
          scoring: mem0 ? "config-matrix-mem0" : "config-matrix-ninai", engine,
          description: "Pipeline counts from a scripted writer, not a measure of any model's accuracy."
            + (mem0 ? " This is Anril's coordinator test around Mem0, not Mem0's native accuracy." : ""),
          format: "config-matrix@1", provenance: "offline_simulated",
        },
        meta, cases, { configuration: { extractionTiming: timing, writer: "scripted (no model)" } },
      ));
      out.cases.push(...cases);
    }
    out.notes.push("The matrix has no per-language split (shown as mixed) and no legend for its letters.");
    if (unpriced) out.notes.push(`${unpriced} entries include unpriced calls, so their cost is unknown.`);
    return out;
  },
};
