import { describe, expect, it } from "vitest";
import { DEVELOPER_HOME, DEVELOPER_NAV, developerPage } from "./nav";

describe("developer console pages", () => {
  it("lists the six pages once each, and starts on the first", () => {
    expect(DEVELOPER_NAV.map((p) => p.label)).toEqual([
      "Bugs and fixes", "Agent activity", "Agent rules and cost", "Schedulers", "Backend health", "Logs and webhooks",
    ]);
    expect(new Set(DEVELOPER_NAV.map((p) => p.slug)).size).toBe(6);
    expect(DEVELOPER_HOME).toBe("/developer/bugs");
  });

  it("knows its own pages only", () => {
    expect(developerPage("health")?.label).toBe("Backend health");
    expect(developerPage("login")).toBeNull();
    expect(developerPage("toString")).toBeNull();
    expect(DEVELOPER_NAV.filter((p) => !p.soon).map((p) => p.slug)).toEqual(["bugs", "schedulers", "health", "logs"]); // built
  });
});
