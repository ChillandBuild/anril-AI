import { describe, expect, it } from "vitest";
import { hopFrames, hopStart, hopTravel } from "./ActiveIndicator";

describe("the teal square's hop", () => {
  it("lands on the row wherever the row has moved to meanwhile", () => {
    // Bug: the hop was aimed at the row's place before the menu above it
    // closed, so the square landed up to 306px below it and then jumped back.
    const frames = hopFrames(0, -406);
    expect(frames[0].transform).toBe("translate(0px, -406px)");
    expect(frames.at(-1)!.transform).toBe("translate(0px, 0px) rotate(180deg)");
  });

  it("starts from the old row when that row is in view", () => {
    expect(hopStart(11, 457)).toBe(11);
  });

  it("starts at the edge of the list when the old row is scrolled out of view", () => {
    expect(hopStart(-240, 457)).toBe(-8);
    expect(hopStart(900, 457)).toBe(449);
  });

  it("covers the way in step with its frames", () => {
    // Same stops as hopFrames: still while it squashes, halfway at the top of the arc, there at 0.82.
    [[0, 0], [0.12, 0], [0.31, 0.25], [0.5, 0.5], [0.82, 1], [1, 1]].forEach(([progress, way]) =>
      expect(hopTravel(progress)).toBeCloseTo(way));
  });
});
