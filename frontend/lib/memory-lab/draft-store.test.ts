import { describe, expect, it } from "vitest";
import { defaultDraft } from "./config-draft";
import { DRAFT_STORE_KEY, deleteDraft, diffDrafts, freeName, loadDrafts, saveDraft, type DraftStorage } from "./draft-store";

function memory(initial?: string): DraftStorage {
  const map = new Map<string, string>(initial === undefined ? [] : [[DRAFT_STORE_KEY, initial]]);
  return { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => void map.set(k, v) };
}
const draft = (name: string) => ({ ...defaultDraft(), name });

describe("draft store", () => {
  it("round trips, renames and deletes, one tenant at a time", () => {
    const s = memory();
    expect(saveDraft(s, "kelir", draft("A"), null)).toBeNull();
    expect(saveDraft(s, "other", draft("A"), null)).toBeNull();
    expect(loadDrafts(s, "kelir")).toEqual({ drafts: [draft("A")], problems: [] });
    expect(saveDraft(s, "kelir", draft("B"), "A")).toBeNull();
    expect(loadDrafts(s, "kelir").drafts.map((d) => d.name)).toEqual(["B"]);
    deleteDraft(s, "kelir", "B");
    expect(loadDrafts(s, "kelir").drafts).toEqual([]);
    expect(loadDrafts(s, "other").drafts.map((d) => d.name)).toEqual(["A"]);
  });

  it("refuses a taken name and a draft that would not read back", () => {
    const s = memory();
    saveDraft(s, "t", draft("A"), null);
    expect(saveDraft(s, "t", draft("A"), null)).toMatch(/already has this name/);
    expect(saveDraft(s, "t", { ...draft("B"), extractionMode: "single", batchSize: NaN }, null)).toMatch(/batchSize/);
  });

  it("ignores damaged entries with a message and keeps them on save", () => {
    const s = memory(JSON.stringify({ t: [{ nonsense: true }, draft("ok")] }));
    expect(loadDrafts(s, "t").drafts.map((d) => d.name)).toEqual(["ok"]);
    expect(loadDrafts(s, "t").problems[0]).toMatch(/1 saved draft is damaged/);
    saveDraft(s, "t", draft("new"), null);
    expect(JSON.parse(s.getItem(DRAFT_STORE_KEY)!).t).toHaveLength(3);
  });

  it("says so when the whole store is unreadable", () => {
    for (const raw of ["{oops", "[1]", "null"]) {
      expect(loadDrafts(memory(raw), "t")).toMatchObject({ drafts: [], problems: [expect.stringMatching(/could not be read/)] });
    }
    expect(loadDrafts(memory(), "__proto__").drafts).toEqual([]);
  });

  it("lists only differing fields, and finds a free name", () => {
    const b = { ...draft("B"), batchSize: 8, specialisedWriters: { ...draft("B").specialisedWriters, episodic: "openai/gpt-6-luna" } };
    expect(diffDrafts(draft("A"), b).map((d) => d.field)).toEqual(["specialisedWriters.episodic", "batchSize"]);
    expect(freeName("A", ["A", "A (2)"])).toBe("A (3)");
  });
});
