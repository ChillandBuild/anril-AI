import { createHash } from "node:crypto";
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { DEFAULT_TENANT, defaultRun, knownTenant, loadLab, tenantRunMetrics, tenantRuns } from "./load";
import { SYNTHETIC } from "./synthetic";

const TENANTS = SYNTHETIC.tenants.map((t) => t.id);
const DATA = path.join(__dirname, "data");
const files = (dir: string): string[] => readdirSync(dir).flatMap((f) => (statSync(path.join(dir, f)).isDirectory() ? files(path.join(dir, f)) : [path.join(dir, f)]));
const hashes = () => files(DATA).sort().map((f) => `${f} ${createHash("sha256").update(readFileSync(f)).digest("hex")}`);

const network = vi.fn(() => { throw new Error("Memory Lab must not use the network"); });
let before: string[];
beforeAll(() => { vi.stubGlobal("fetch", network); before = hashes(); });
afterAll(() => vi.unstubAllGlobals());

describe("one client's slice", () => {
  it("holds nothing that belongs to another client, even when every run id is asked for", () => {
    const everyRun = TENANTS.flatMap((t) => tenantRuns(t).map((r) => r.id));
    for (const t of TENANTS) {
      const d = loadLab(t, everyRun);
      expect(d.cases.length, t).toBeGreaterThan(0);
      const scopes = [...d.cases, ...d.operations, ...d.incidents, ...d.cases.flatMap((c) => c.memories ?? [])].map((x) => x.scope.tenantId);
      expect(Array.from(new Set(scopes)), t).toEqual([t]);
      expect(d.budgets.every((b) => b.tenantId === t)).toBe(true);
      expect(d.runs.every((r) => r.tenantIds.includes(t))).toBe(true);
    }
  });
  it("names no other client in the notes or in a shared run", () => {
    for (const t of TENANTS) {
      const d = loadLab(t, []);
      const others = SYNTHETIC.tenants.filter((x) => x.id !== t).flatMap((x) => [x.id, x.name]);
      for (const n of d.notices) for (const o of others) expect(n.toLowerCase()).not.toContain(o.toLowerCase());
    }
  });
  it("drops a run that is not this client's", () => {
    expect(loadLab("astrotamil", ["demo-kelir-ninai"]).cases).toEqual([]);
    expect(knownTenant("../kelir")).toBe(false);
    expect(() => loadLab("nobody", [])).toThrow();
  });
  it("counts only this client's conversations in its headline numbers", () => {
    for (const t of TENANTS) {
      const run = defaultRun(t)!;
      const shown = tenantRunMetrics(t)[run.id].find((m) => m.id === "conversations")!;
      expect(shown.numerator).toBe(loadLab(t, [run.id]).cases.length);
    }
  });
});

describe("offline and read-only", () => {
  it("made no network call and changed no saved result", () => {
    loadLab(DEFAULT_TENANT, tenantRuns(DEFAULT_TENANT).map((r) => r.id));
    expect(network).not.toHaveBeenCalled();
    expect(hashes()).toEqual(before);
  });
  it("carries nothing that looks like a key", () => {
    const text = files(DATA).map((f) => readFileSync(f, "utf8")).join("\n");
    expect(text).not.toMatch(/\bsk-[A-Za-z0-9_-]{16,}|\bAIza[0-9A-Za-z_-]{30,}|Bearer [A-Za-z0-9._-]{16,}|eyJ[A-Za-z0-9_-]{20,}\.|service_role/);
  });
});
