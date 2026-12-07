import { describe, expect, it } from "vitest";
import { PAGE_SIZE, filterCounts, filterHandovers, visibleItems } from "./handoverFilter";
import type { BrainHandover, HandoverKind } from "./types";

function item(id: string, kind: HandoverKind): BrainHandover {
  return { handover_id: id, lead_id: `lead-${id}`, reason: "r", kind, likely_question: null, opened_at: "2026-12-07T09:00:00Z" };
}

const FIVE: BrainHandover[] = [
  item("1", "knowledge_gap"),
  item("2", "knowledge_gap"),
  item("3", "asked_for_human"),
  item("4", "asked_for_human"),
  item("5", "payment"),
];

function many(n: number): BrainHandover[] {
  return Array.from({ length: n }, (_, i) => item(String(i), "knowledge_gap"));
}

describe("handoverFilter", () => {
  it("all returns everything", () => {
    expect(filterHandovers(FIVE, "all")).toHaveLength(5);
  });

  it("knowledge gap filters", () => {
    expect(filterHandovers(FIVE, "knowledge_gap").map((h) => h.handover_id)).toEqual(["1", "2"]);
  });

  it("other holds the payment row", () => {
    expect(filterHandovers(FIVE, "other").map((h) => h.handover_id)).toEqual(["5"]);
  });

  it("counts add up to total", () => {
    expect(filterCounts(FIVE)).toEqual({ all: 5, knowledge_gap: 2, asked_for_human: 2, other: 1 });
  });

  it("load more reveals 10", () => {
    expect(PAGE_SIZE).toBe(10);
    const v = visibleItems(many(23), 10);
    expect(v.rows).toHaveLength(10);
    expect(v.remaining).toBe(13);
  });

  it("remaining is zero at the end", () => {
    const v = visibleItems(many(23), 30);
    expect(v.rows).toHaveLength(23);
    expect(v.remaining).toBe(0);
  });

  it("empty list yields zero counts", () => {
    expect(filterCounts([])).toEqual({ all: 0, knowledge_gap: 0, asked_for_human: 0, other: 0 });
  });
});
