import { afterEach, describe, expect, it, vi } from "vitest";
import { checkConsoleAccess } from "./console-access";

const reply = (status: number, body: unknown = {}) =>
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { status })));

afterEach(() => vi.unstubAllGlobals());

describe("may this login open the console", () => {
  it("lets someone in only when the server says yes by name", async () => {
    reply(200, { is_developer: true });
    expect(await checkConsoleAccess("developer", "tok")).toBe("ok");
    expect(await checkConsoleAccess("operator", "tok")).toBe("denied");
    reply(200, { is_system_admin: true });
    expect(await checkConsoleAccess("operator", "tok")).toBe("ok");
    reply(200, { is_developer: "true" });
    expect(await checkConsoleAccess("developer", "tok")).toBe("denied");
  });

  it("asks that console's own address with the login's token", async () => {
    reply(200, { is_developer: true });
    await checkConsoleAccess("developer", "tok");
    const [url, init] = vi.mocked(fetch).mock.calls[0];
    expect(String(url)).toMatch(/\/api\/v1\/developer\/me$/);
    expect((init?.headers as Record<string, string>).Authorization).toBe("Bearer tok");
  });

  it("tells a refusal from a server problem, and lets nobody in for either", async () => {
    for (const status of [401, 403]) {
      reply(status);
      expect(await checkConsoleAccess("developer", "tok")).toBe("denied");
    }
    reply(500);
    expect(await checkConsoleAccess("developer", "tok")).toBe("unreachable");
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("network"); }));
    expect(await checkConsoleAccess("developer", "tok")).toBe("unreachable");
  });

  it("refuses without asking when there is no token", async () => {
    reply(200, { is_developer: true });
    expect(await checkConsoleAccess("developer", undefined)).toBe("denied");
    expect(fetch).not.toHaveBeenCalled();
  });
});
