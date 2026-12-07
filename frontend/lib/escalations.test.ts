import { describe, expect, it, vi } from "vitest";
import { fetchAllPages } from "./escalations";

describe("fetchAllPages (Chats › Needs you loads every pending handover)", () => {
  it("keeps paging until a short page, so 60 pending → 60 rows", async () => {
    const all = Array.from({ length: 60 }, (_, i) => ({ id: `h${i}` }));
    const page = vi.fn(async (offset: number, limit: number) => all.slice(offset, offset + limit));

    const rows = await fetchAllPages(page, 50);

    expect(rows).toHaveLength(60);
    expect(page.mock.calls).toEqual([[0, 50], [50, 50]]);
  });

  it("asks for one more page when the last page is exactly full", async () => {
    const all = Array.from({ length: 100 }, (_, i) => ({ id: `h${i}` }));
    const page = vi.fn(async (offset: number, limit: number) => all.slice(offset, offset + limit));

    const rows = await fetchAllPages(page, 50);

    expect(rows).toHaveLength(100);
    expect(page).toHaveBeenCalledTimes(3);
  });

  it("drops a row that moved between pages while loading (no duplicate ids)", async () => {
    const pages = [[{ id: "a" }, { id: "b" }], [{ id: "b" }]];
    const page = vi.fn(async (offset: number) => pages[offset / 2] ?? []);

    const rows = await fetchAllPages(page, 2);

    expect(rows.map((r) => r.id)).toEqual(["a", "b"]);
  });

  it("stops at the safety cap instead of looping forever", async () => {
    const page = vi.fn(async (_offset: number, limit: number) =>
      Array.from({ length: limit }, (_, i) => ({ id: `x${_offset + i}` })),
    );

    const rows = await fetchAllPages(page, 100, 3);

    expect(page).toHaveBeenCalledTimes(3);
    expect(rows).toHaveLength(300);
  });
});
