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
});
