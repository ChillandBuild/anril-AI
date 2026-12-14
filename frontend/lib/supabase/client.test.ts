import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

describe("createClient picks the login by the forced scope", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_URL", "https://proj.supabase.co");
    vi.stubEnv("NEXT_PUBLIC_SUPABASE_ANON_KEY", "anon-key");
  });
  afterEach(() => vi.unstubAllEnvs());

  it("gives the operator and the dashboard different clients, and the same one each time", async () => {
    const { createClient, setLoginScope } = await import("./client");
    setLoginScope("dashboard");
    const dashboard = createClient();
    setLoginScope("operator");
    const operator = createClient();
    expect(operator).not.toBe(dashboard);
    expect(createClient()).toBe(operator);
    setLoginScope("dashboard");
    expect(createClient()).toBe(dashboard);
    setLoginScope(null);
    expect(createClient()).toBe(dashboard); // no window here: goes by the default (dashboard)
  });

  it("uses the operator login on dashboard pages only while an admin is acting for a client", async () => {
    const { createClient, setLoginScope } = await import("./client");
    setLoginScope(null);
    const normal = createClient();
    vi.stubGlobal("document", { cookie: "anril-acting-tenant=00000000-0000-0000-0000-0000000000b2" });
    const acting = createClient();
    expect(acting).not.toBe(normal);
    vi.stubGlobal("document", { cookie: "" });
    expect(createClient()).toBe(normal); // header gone: the client login again
    vi.unstubAllGlobals();
  });

  it("keeps the three logins apart when one page visit moves between them", async () => {
    // With a browser window the library returns the first client it ever made, unless told not to.
    const { createClient } = await import("./client");
    const at = (pathname: string, cookie = "") => {
      const document = { cookie, visibilityState: "visible" };
      const events = { addEventListener: () => {}, removeEventListener: () => {} };
      vi.stubGlobal("document", document);
      vi.stubGlobal("window", { document, location: { pathname, href: `https://x.test${pathname}` }, ...events });
      return createClient();
    };
    const key = (c: unknown) => (c as { auth: { storageKey: string } }).auth.storageKey;
    const dashboard = at("/dashboard/leads");
    const operator = at("/operator/login");
    const developer = at("/developer/login");
    expect(new Set([dashboard, operator, developer]).size).toBe(3);
    expect(key(operator)).toBe("sb-operator-auth-token");
    expect(key(developer)).toBe("sb-developer-auth-token");
    expect(key(dashboard)).toBe("sb-proj-auth-token");
    // an admin acting for a client in another tab does not change the developer login
    expect(at("/developer/bugs", "anril-acting-tenant=00000000-0000-0000-0000-0000000000b2")).toBe(developer);
    for (const c of [dashboard, operator, developer]) {
      await c.auth.getSession(); // finishes starting up, which still needs the fake window
      await c.auth.stopAutoRefresh();
    }
    await new Promise((done) => setTimeout(done, 0));
    vi.unstubAllGlobals();
  });
});
