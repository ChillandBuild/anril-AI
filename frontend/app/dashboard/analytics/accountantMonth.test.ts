import { describe, expect, it } from "vitest";
import { accountantMonthFromParam } from "./accountantMonth";

describe("accountantMonthFromParam", () => {
  it("uses a good YYYY-MM", () => expect(accountantMonthFromParam("2026-10", "2026-11")).toBe("2026-10"));
  it("falls back on junk, a bad month or nothing", () => {
    expect(accountantMonthFromParam("October", "2026-11")).toBe("2026-11");
    expect(accountantMonthFromParam("2026-13", "2026-11")).toBe("2026-11");
    expect(accountantMonthFromParam(null, "2026-11")).toBe("2026-11");
  });
});
