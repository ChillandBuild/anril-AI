import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({ auth: { getSession: async () => ({ data: { session: { access_token: "tok" } } }) } }),
}));
import { developerFetch } from "./developer";

afterEach(() => vi.unstubAllGlobals());

describe("developerFetch", () => {
  it("sends the developer login and never the admin's acting-for-a-client header", async () => {
    vi.stubGlobal("document", { cookie: "anril-acting-tenant=00000000-0000-0000-0000-0000000000b2" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
    await developerFetch("/logs?days=7");
    const [url, init] = vi.mocked(fetch).mock.calls[0];
    expect(String(url)).toMatch(/\/api\/v1\/developer\/logs\?days=7$/);
    expect(init?.headers).toEqual({ Authorization: "Bearer tok" });
  });

  it("sends a change as JSON", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
    await developerFetch("/bugs/1", { method: "PATCH", body: { status: "merged" } });
    const init = vi.mocked(fetch).mock.calls[0][1];
    expect([init?.method, init?.body]).toEqual(["PATCH", '{"status":"merged"}']);
    expect(init?.headers).toEqual({ Authorization: "Bearer tok", "Content-Type": "application/json" });
  });

  it("passes on the server's own reason, or the status when there is none", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response('{"detail":"Job is paused"}', { status: 409 })));
    await expect(developerFetch("/schedulers")).rejects.toThrow("Job is paused");
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>", { status: 502 })));
    await expect(developerFetch("/schedulers")).rejects.toThrow("Request failed (502)");
  });
});
