import { describe, it, expect } from "vitest";
import {
  lineDiff,
  normalizeText,
  splitLines,
  wordCount,
} from "./descriptionDiff";

describe("splitLines", () => {
  it("matches the backend splitter", () => {
    expect(splitLines("a\r\nb\n")).toEqual(["a", "b"]);
    expect(splitLines("a\n\n")).toEqual(["a", ""]);
    expect(splitLines("")).toEqual([]);
  });
});

describe("small helpers", () => {
  it("normalizeText ignores spacing and blank lines", () => {
    expect(normalizeText("a  b\n\n c ")).toBe(normalizeText("a b\nc"));
  });

  it("wordCount counts words", () => {
    expect(wordCount("  one two\nthree ")).toBe(3);
  });

  it("lineDiff marks added and removed lines", () => {
    expect(lineDiff("a\nb\nc", "a\nc\nd")).toEqual([
      { type: "same", text: "a" }, { type: "remove", text: "b" }, { type: "same", text: "c" }, { type: "add", text: "d" },
    ]);
  });
});
