import { beforeEach, describe, expect, it, vi } from "vitest";

const apiFetchMock = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));

import { businessLinesApi, lineError } from "./businessLinesApi";
import { cachedRead, resetBusinessLines, storeRead } from "./businessLinesCache";

describe("lineError", () => {
  it("asks for a name when empty or blank", () => {
    expect(lineError("", [])).toBe("Add a name");
    expect(lineError("   ", [])).toBe("Add a name");
  });
  it("refuses more than 20 letters", () => {
    expect(lineError("a".repeat(21), [])).toBe("Keep it to 20 letters (WhatsApp button limit)");
    expect(lineError("a".repeat(20), [])).toBeNull();
  });
  it("refuses a duplicate, ignoring case and spaces", () => {
    expect(lineError("consultation", ["Consultation"])).toBe("You already have this one");
    expect(lineError("  Consultation ", ["Consultation"])).toBe("You already have this one");
  });
  it("accepts a fresh name", () => {
    expect(lineError("Astro books", ["Consultation"])).toBeNull();
  });
});

describe("businessLinesApi", () => {
  beforeEach(() => apiFetchMock.mockReset().mockResolvedValue({}));

  it("add posts to /api/v1/business-lines/", async () => {
    await businessLinesApi.add({ name: "Astro books", blurb: "", about: "" });
    expect(apiFetchMock).toHaveBeenCalledWith("/api/v1/business-lines/", {
      method: "POST",
      body: JSON.stringify({ name: "Astro books", blurb: "", about: "" }),
    });
  });
  it("saveSettings always sends enabled with the welcome", async () => {
    await businessLinesApi.saveSettings({ enabled: false, welcome: "Hi" });
    expect(apiFetchMock).toHaveBeenCalledWith("/api/v1/business-lines/settings", {
      method: "PUT",
      body: JSON.stringify({ enabled: false, welcome: "Hi" }),
    });
  });
  it("archive deletes, update patches, setLeadLine patches the lead", async () => {
    await businessLinesApi.archive("l1");
    expect(apiFetchMock).toHaveBeenLastCalledWith("/api/v1/business-lines/l1", { method: "DELETE" });
    await businessLinesApi.update("l1", { name: "X" });
    expect(apiFetchMock).toHaveBeenLastCalledWith("/api/v1/business-lines/l1", { method: "PATCH", body: JSON.stringify({ name: "X" }) });
    await businessLinesApi.setLeadLine("lead9", null);
    expect(apiFetchMock).toHaveBeenLastCalledWith("/api/v1/business-lines/leads/lead9", {
      method: "PATCH",
      body: JSON.stringify({ business_line_id: null }),
    });
  });
});

describe("shared read is forgotten after a change", () => {
  beforeEach(() => apiFetchMock.mockReset().mockResolvedValue({}));

  it.each([
    ["saveSettings", () => businessLinesApi.saveSettings({ enabled: true, welcome: "Hi" })],
    ["add", () => businessLinesApi.add({ name: "A", blurb: "", about: "" })],
    ["update", () => businessLinesApi.update("x", { about: "t" })],
    ["archive", () => businessLinesApi.archive("x")],
  ])("%s resets the cache", async (_n, call) => {
    storeRead(Promise.resolve(1));
    await call();
    expect(cachedRead()).toBeNull();
  });

  it("a failed change keeps it, and a plain read does not reset it", async () => {
    storeRead(Promise.resolve(1));
    apiFetchMock.mockRejectedValueOnce(new Error("nope"));
    await expect(businessLinesApi.archive("x")).rejects.toThrow();
    expect(cachedRead()).not.toBeNull();
    await businessLinesApi.get();
    expect(cachedRead()).not.toBeNull();
    resetBusinessLines();
  });
});
