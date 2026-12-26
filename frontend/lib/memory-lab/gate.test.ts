import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { openLab } from "@/app/developer/(memory-lab)/memory-lab/open";

const m = vi.hoisted(() => ({ user: null as { email: string } | null, load: vi.fn(), check: vi.fn() }));
vi.mock("next/headers", () => ({ headers: async () => new Headers({ host: "anril.example" }) }));
vi.mock("next/navigation", () => ({
  notFound: () => { throw new Error("NOT_FOUND"); },
  redirect: (to: string) => { throw new Error(`REDIRECT ${to}`); },
}));
vi.mock("@/lib/supabase/server", () => ({
  createDeveloperClient: async () => ({
    auth: { getUser: async () => ({ data: { user: m.user } }), getSession: async () => ({ data: { session: { access_token: "t" } } }) },
  }),
}));
vi.mock("@/lib/console-access", () => ({ checkConsoleAccess: m.check }));
vi.mock("./load", async (original) => {
  const real = await original<typeof import("./load")>();
  return { ...real, loadLab: (...args: Parameters<typeof real.loadLab>) => { m.load(); return real.loadLab(...args); } };
});

beforeEach(() => {
  vi.stubEnv("MEMORY_LAB", "developer");
  m.user = { email: "dev@example.test" };
  m.load.mockClear();
  m.check.mockReset();
});
afterEach(() => vi.unstubAllEnvs());

it("loads nothing when the backend cannot confirm a signed-in developer", async () => {
  m.check.mockResolvedValue("unreachable");
  expect(await openLab({ tenant: "kelir" })).toBeNull();
  expect(m.load).not.toHaveBeenCalled();
});

it("sends a signed-in account that is not a developer to the login, and loads nothing", async () => {
  m.check.mockResolvedValue("denied");
  await expect(openLab({ tenant: "kelir" })).rejects.toThrow("REDIRECT /developer/login");
  expect(m.load).not.toHaveBeenCalled();
});

it("does not ask the backend when nobody is signed in", async () => {
  m.user = null;
  await expect(openLab({})).rejects.toThrow("REDIRECT /developer/login");
  expect(m.check).not.toHaveBeenCalled();
  expect(m.load).not.toHaveBeenCalled();
});

it("does not exist when switched off, whoever asks", async () => {
  vi.stubEnv("MEMORY_LAB", "");
  await expect(openLab({})).rejects.toThrow("NOT_FOUND");
  expect(m.load).not.toHaveBeenCalled();
});

it("opens for a confirmed developer", async () => {
  m.check.mockResolvedValue("ok");
  expect((await openLab({ tenant: "kelir" }))?.data.tenant.id).toBe("kelir");
  expect(m.check).toHaveBeenCalledWith("developer", "t", 8000);
});
