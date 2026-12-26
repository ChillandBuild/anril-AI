import { describe, expect, it } from "vitest";
import { memoryLabAccess, type AccessInput } from "./access";

const local: AccessInput = {
  mode: "offline", nodeEnv: "development", hosted: false, host: "localhost:3417", forwardedHost: null, forwardedFor: null,
};

describe("who may open Memory Lab", () => {
  it("is off unless switched on, whatever the value typed", () => {
    for (const mode of [undefined, "", "1", "true", "OFFLINE", "on"]) {
      expect(memoryLabAccess({ ...local, mode })).toBe("disabled");
    }
  });

  it("asks for the developer login when switched on, everywhere", () => {
    expect(memoryLabAccess({ ...local, mode: "developer" })).toBe("needs_developer");
    expect(memoryLabAccess({ ...local, mode: "developer", nodeEnv: "production", hosted: true, host: "www.anrilaitech.com" })).toBe("needs_developer");
  });

  it("skips the login only on this computer in development", () => {
    expect(memoryLabAccess(local)).toBe("offline");
    expect(memoryLabAccess({ ...local, host: "127.0.0.1:3417", forwardedHost: "localhost:3417", forwardedFor: "::1" })).toBe("offline");
    for (const change of [
      { nodeEnv: "production" }, { nodeEnv: undefined }, { hosted: true }, { host: null },
      { host: "192.168.1.5:3417" }, { host: "localhost.evil.com" }, { host: "evil.com:3417" },
      { forwardedHost: "anril.example.com" }, { forwardedFor: "10.0.0.4" }, { forwardedFor: "127.0.0.1, 203.0.113.9" },
    ]) {
      expect(memoryLabAccess({ ...local, ...change }), JSON.stringify(change)).toBe("disabled");
    }
  });
});
