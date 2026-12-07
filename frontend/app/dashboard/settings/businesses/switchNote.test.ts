import { describe, expect, it } from "vitest";
import { switchNote } from "./switchNote";

describe("switchNote", () => {
  it("off with fewer than 2 businesses: asks for 2", () => {
    expect(switchNote(false, 1)).toBe("Add at least 2 businesses to turn this on.");
  });

  it("on but fewer than 2 businesses: says customers do not see the choice yet", () => {
    expect(switchNote(true, 1)).toBe("Turned on, but customers only see the choice once you have 2 businesses.");
    expect(switchNote(true, 0)).toBe("Turned on, but customers only see the choice once you have 2 businesses.");
  });

  it("on with 2 or more: the Description reminder", () => {
    expect(switchNote(true, 2)).toBe(
      "Your Description goes to every customer. Move anything about only one business into that business's About.",
    );
  });

  it("off with 2 or more: nothing", () => {
    expect(switchNote(false, 3)).toBeNull();
  });
});
