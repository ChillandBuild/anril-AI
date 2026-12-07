import { describe, expect, it } from "vitest";
import { formatDate, formatPhone } from "./utils";

describe("formatPhone", () => {
  it("formats Indian numbers", () => {
    expect(formatPhone("+918946050421")).toBe("+91 89460 50421");
  });
  it("formats Sri Lankan numbers", () => {
    expect(formatPhone("+94779598635")).toBe("+94 77 959 8635");
  });
  it("reads a bare 10-digit number as India", () => {
    expect(formatPhone("8946050421")).toBe("+91 89460 50421");
  });
  it("reads bare 12 digits with country code", () => {
    expect(formatPhone("918946050421")).toBe("+91 89460 50421");
  });
  it("returns junk unchanged", () => {
    expect(formatPhone("abc")).toBe("abc");
  });
  it("dashes empty", () => {
    expect(formatPhone(null)).toBe("—");
  });
});

describe("formatDate", () => {
  const year = new Date().getFullYear();
  it("full", () => {
    expect(formatDate(new Date(2026, 10, 25))).toBe("25 Nov 2026");
  });
  it("short this year drops the year", () => {
    expect(formatDate(new Date(year, 10, 5), { short: true })).toBe("5 Nov");
  });
  it("short other year keeps the year", () => {
    expect(formatDate(new Date(year - 1, 10, 5), { short: true })).toBe(`5 Nov ${year - 1}`);
  });
  it("invalid", () => {
    expect(formatDate("nope")).toBe("—");
    expect(formatDate(null)).toBe("—");
  });
});

describe("formatDate uses India's calendar day", () => {
  it("reads 23:30 UTC as the next day in India", () => {
    expect(formatDate("2026-11-24T23:30:00Z")).toBe("25 Nov 2026");
  });
  it("keeps a bare date on that day", () => {
    expect(formatDate("2026-11-25")).toBe("25 Nov 2026");
  });
});
