import { describe, expect, it } from "vitest";
import { errorDetailText } from "./api";

describe("errorDetailText", () => {
  it("shows the plain message of a {code, message} detail (template_ai_off)", () => {
    expect(errorDetailText({ code: "template_ai_off", message: "Needs your key." }, "Request failed")).toBe("Needs your key.");
  });
  it("keeps string and list details, and falls back otherwise", () => {
    expect(errorDetailText("Nope", "x")).toBe("Nope");
    expect(errorDetailText([{ msg: "too long" }], "x")).toBe("too long");
    expect(errorDetailText({ code: "a" }, "x")).toBe("x");
    expect(errorDetailText(undefined, "x")).toBe("x");
  });
});
