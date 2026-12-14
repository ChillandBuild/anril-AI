import { describe, expect, it } from "vitest";
import { planSteady, scrollFor, type SteadyInput } from "./steadyPlan";

// Numbers measured on the real menu: Anril Setup open (306px), the list
// scrolled to its end, Settings clicked. 457px of list shows at a time.
const SETTINGS: SteadyInput = {
  rowTop: 758, rowHeight: 40, scroll: 341, view: 457, content: 798,
  grows: [{ above: true, by: -306 }],
};

/** What the eye sees at each step of the close: the row, and the list's end. */
function play(input: SteadyInput) {
  const plan = planSteady(input);
  const above = input.grows.reduce((sum, g) => sum + (g.above ? g.by : 0), 0);
  const all = input.grows.reduce((sum, g) => sum + g.by, 0);
  return Array.from({ length: 21 }, (_, i) => {
    const p = i / 20;
    const rowTop = input.rowTop + above * p;
    const scroll = scrollFor(plan, p, rowTop);
    return { row: rowTop - scroll, end: input.content + all * p - scroll, scroll };
  });
}

describe("the menu list while a section closes", () => {
  it("keeps the clicked row still and shows no empty gap below it", () => {
    // Bug: the list scrolled 290px past its end, then snapped back.
    for (const step of play(SETTINGS)) {
      expect(step.row).toBeCloseTo(417);
      expect(step.end).toBeGreaterThanOrEqual(457 - 0.001);
    }
    expect(play(SETTINGS).at(-1)!.scroll).toBeCloseTo(35);
  });

  it("only ever moves a row one way when it cannot stay still", () => {
    // Scrolled a little: less list above the view than the section takes away.
    const rows = play({ ...SETTINGS, scroll: 180 }).map((s) => s.row);
    expect(rows[0]).toBeCloseTo(578);
    expect(rows.at(-1)).toBeCloseTo(452);
    rows.slice(1).forEach((row, i) => expect(row).toBeLessThanOrEqual(rows[i] + 0.001));
  });

  it("moves evenly when the closed list is shorter than the window", () => {
    const rows = play({ ...SETTINGS, view: 601, scroll: 197 }).map((s) => s.row);
    const steps = rows.slice(1).map((row, i) => rows[i] - row);
    expect(rows.at(-1)).toBeCloseTo(452);
    steps.forEach((step) => expect(step).toBeCloseTo(steps[0]));
  });

  it("leaves a row above the closing section where it is while there is list to show", () => {
    const steps = play({ rowTop: 80, rowHeight: 40, scroll: 20, view: 457, content: 798, grows: [{ above: false, by: -306 }] });
    steps.forEach((s) => expect(s.row).toBeCloseTo(60));
  });

  it("brings a menu opened in place of another into view", () => {
    // Commerce clicked while Anril Setup is open: its 186px of rows would end under the fold.
    const input: SteadyInput = {
      rowTop: 634, rowHeight: 40, scroll: 341, view: 457, content: 798,
      grows: [{ above: true, by: -306 }, { above: false, by: 186 }], reveal: 186,
    };
    const last = play(input).at(-1)!;
    expect(last.row + 40 + 186).toBeCloseTo(457);
  });

  it("never hides the clicked heading to show a menu taller than the list", () => {
    const last = play({
      rowTop: 634, rowHeight: 40, scroll: 341, view: 200, content: 798,
      grows: [{ above: true, by: -306 }, { above: false, by: 400 }], reveal: 400,
    }).at(-1)!;
    expect(last.row).toBeCloseTo(0);
  });
});
