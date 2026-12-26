import { describe, expect, it } from "vitest";
import type { MemoryRecord } from "./contract";
import { chainOf, searchMemories } from "./memory-view";
import { SYNTHETIC } from "./synthetic";

const rowsOf = (runId: string) => SYNTHETIC.cases.filter((c) => c.runId === runId).flatMap((c) => (c.memories ?? []).map((m) => ({ m, c })));
const mem = (id: string, supersedes: string | null, supersededBy: string | null) => ({ id, supersedes, supersededBy }) as MemoryRecord;

describe("inspector", () => {
  it("orders a chain oldest to newest from any member", () => {
    const all = [mem("c", "b", null), mem("a", null, "b"), mem("b", "a", "c"), mem("z", null, null)];
    for (const m of all.slice(0, 3)) expect(chainOf(all, m).map((x) => x.id)).toEqual(["a", "b", "c"]);
    expect(chainOf(all, all[3]).map((x) => x.id)).toEqual(["z"]);
  });
  it("follows a link recorded on one side only, and survives a loop", () => {
    expect(chainOf([mem("a", null, "b"), mem("b", null, null)], mem("b", null, null)).map((x) => x.id)).toEqual(["a", "b"]);
    expect(chainOf([mem("a", "b", "b"), mem("b", "a", "a")], mem("a", "b", "b"))).toHaveLength(2);
  });
  it("filters without changing a record", () => {
    const rows = rowsOf("demo-kelir-ninai");
    const before = JSON.stringify(rows);
    expect(searchMemories(rows, {})).toHaveLength(rows.length);
    const replaced = searchMemories(rows, { status: "superseded" });
    expect(replaced.length).toBeGreaterThan(0);
    expect(replaced.every((x) => x.m.status === "superseded")).toBe(true);
    expect(searchMemories(rows, { text: "BANGALORE" }).length).toBeGreaterThan(0);
    expect(searchMemories(rows, { text: "no such words" })).toEqual([]);
    expect(JSON.stringify(rows)).toBe(before);
  });
  it("keeps memory ids unique inside a run", () => {
    for (const r of SYNTHETIC.runs) {
      const ids = rowsOf(r.id).map((x) => x.m.id);
      expect(new Set(ids).size, r.id).toBe(ids.length);
    }
  });
});
