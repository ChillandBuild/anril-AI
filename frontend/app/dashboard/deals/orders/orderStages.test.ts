import { describe, expect, it } from "vitest";
import type { OrderDetail, OrderStage } from "@/lib/api";
import { addStage, canMoveStage, moveStage, moveText, previewWords, showsStage, stagesProblem } from "./orderStages";

const st = (name: string, tell_customer = false, message = ""): OrderStage => ({ name, tell_customer, message });
const names = (list: OrderStage[]) => list.map((s) => s.name);

describe("the stage list", () => {
  it("adds up to 6, and the first named one replaces the untouched default", () => {
    expect(names(addStage([st("Working on it")], "Cutting"))).toEqual(["Cutting"]);
    expect(names(addStage([st("Cutting")], "Trial"))).toEqual(["Cutting", "Trial"]);
    const six = ["a", "b", "c", "d", "e", "f"].map((n) => st(n));
    expect(addStage(six, "g")).toBe(six);
    expect(names(addStage([st("Working on it")], ""))).toEqual(["Working on it", ""]);
  });
  it("moves a stage up or down and stops at the ends", () => {
    const list = [st("Cutting"), st("Stitching"), st("Trial")];
    expect(names(moveStage(list, 2, -1))).toEqual(["Cutting", "Trial", "Stitching"]);
    expect(moveStage(list, 0, -1)).toBe(list);
    expect(moveStage(list, 2, 1)).toBe(list);
  });
  it("says what is wrong before saving", () => {
    expect(stagesProblem([st("Cutting"), st("Trial", true, "Come in, {order}")])).toBeNull();
    expect(stagesProblem([])).toMatch(/at least one/);
    expect(stagesProblem([st("Cutting"), st(" cutting ")])).toMatch(/twice/);
    expect(stagesProblem([st("  ")])).toMatch(/name/);
    expect(stagesProblem([st("Trial", true, "Hi {name}")])).toMatch(/\{order\} and \{stage\}/);
  });
  it("previews the filled message", () => {
    expect(previewWords(st("Trial"), "AST-0012")).toBe("Your order AST-0012 is now at: Trial. We'll update you at the next step.");
    expect(previewWords(st("Trial", true, "{order} is at {Stage}, {stage}!"), "D-1")).toBe("D-1 is at Trial, Trial!");
  });
});

function order(over: Record<string, unknown>): OrderDetail {
  return {
    stage: "won", handover: "pickup", delivery: "working", work_stage: { name: "Cutting", position: 0, total: 3, next: "Stitching" },
    settings: { working_label: "Cutting", stages: [st("Cutting"), st("Stitching", true), st("Trial")] }, ...over,
  } as unknown as OrderDetail;
}

describe("the order page control", () => {
  it("shows for an order in hand at a business with stages", () => {
    expect(canMoveStage(order({}))).toBe(true);
    expect(canMoveStage(order({ delivery: "none", work_stage: null }))).toBe(true);
    for (const over of [{ delivery: "ready" }, { delivery: "shipped" }, { stage: "lost" }, { stage: "quoted" }, { handover: "taken" }])
      expect(canMoveStage(order(over))).toBe(false);
  });
  it("stays away for a business with one stage", () => {
    const one = { working_label: "Working on it", stages: [st("Working on it")] };
    expect(canMoveStage(order({ settings: one, work_stage: { name: "Working on it", position: 0, total: 1, next: null } }))).toBe(false);
    expect(canMoveStage(order({ settings: { working_label: "Working on it" } }))).toBe(false);
  });
  it("names the stage on a courier order only when the business has stages", () => {
    expect(showsStage("courier", { name: "Cutting", position: 0, total: 3, next: null })).toBe(true);
    expect(showsStage("courier", { name: "Working on it", position: 0, total: 1, next: null })).toBe(false);
    expect(showsStage("pickup", { name: "Packing", position: 0, total: 1, next: null })).toBe(true);
    expect(showsStage("pickup", null)).toBe(false);
  });
  it("writes a move as the timeline shows it", () => {
    expect(moveText({ from: "Cutting", to: "Trial", by: "Ravi", at: "" })).toBe("Cutting → Trial by Ravi");
    expect(moveText({ from: null, to: "Cutting", by: null, at: "" })).toBe("Cutting");
  });
});
