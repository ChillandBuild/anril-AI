import { describe, expect, it } from "vitest";
import { MAX_NOTE_CHARS, exportNotes, importNotes, notesFor, readStore, setNote, type ReviewNote } from "./annotations";

const note = (text: string, updatedAt = "2026-01-02"): ReviewNote => ({ verdict: "agree", text, updatedAt });

describe("review notes", () => {
  it("keeps each client's notes apart", () => {
    const store = setNote(setNote({}, "kelir", "c1", note("k")), "astrotamil", "c1", note("a"));
    expect(notesFor(store, "kelir").c1.text).toBe("k");
    expect(notesFor(store, "astrotamil").c1.text).toBe("a");
    expect(notesFor(store, "other")).toEqual({});
    expect(exportNotes(store, "kelir")).not.toContain('"a"');
    expect(notesFor(setNote(store, "kelir", "c1", null), "astrotamil").c1.text).toBe("a");
  });
  it("ignores corrupt data and says so", () => {
    expect(readStore("{oops").store).toEqual({});
    expect(readStore("{oops").problem).toMatch(/damaged/);
    expect(readStore("[1]").problem).toMatch(/damaged/);
    const mixed = readStore(JSON.stringify({ kelir: { ok: note("x"), bad: { verdict: "yes" } } }));
    expect(Object.keys(mixed.store.kelir)).toEqual(["ok"]);
    expect(mixed.problem).toMatch(/^1 /);
    expect(readStore(null)).toEqual({ store: {}, problem: null });
  });
  it("caps the text and never trims it", () => {
    const full = "  " + "x".repeat(MAX_NOTE_CHARS - 2);
    expect(setNote({}, "kelir", "c", note(full)).kelir.c.text).toBe(full);
    expect(() => setNote({}, "kelir", "c", note(full + "x"))).toThrow();
    const file = JSON.stringify({ format: "memory-lab-notes-v1", tenantId: "kelir", notes: { c: note(full + "x") } });
    expect(importNotes({}, "kelir", file).ok).toBe(false);
  });
  it("survives export then import, Tamil text untouched", () => {
    const store = setNote({}, "kelir", "c1", note(" சரி \n"));
    const back = importNotes({}, "kelir", exportNotes(store, "kelir"));
    expect(back.ok && back.store).toEqual(store);
    expect(importNotes({}, "astrotamil", exportNotes(store, "kelir")).ok).toBe(false);
  });
  it("keeps the newer note on import", () => {
    const mine = setNote({}, "kelir", "c1", note("new", "2026-03-01"));
    const old = exportNotes(setNote({}, "kelir", "c1", note("old", "2026-01-01")), "kelir");
    const back = importNotes(mine, "kelir", old);
    expect(back.ok && [back.added, back.kept, back.store.kelir.c1.text]).toEqual([0, 1, "new"]);
  });
});
