import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { NAV_LINKS, NAV_SECTIONS } from "@/components/nav/navSections";
import { ADMIN_MODULES } from "./operatorModules";

const clientNavKeys = [
  ...NAV_LINKS.map((l) => l.key),
  ...NAV_SECTIONS.flatMap((s) => s.entries.map((e) => e.key)),
];

describe("operator module registry", () => {
  it("every client menu page has an admin registry entry", () => {
    const covered = new Set(ADMIN_MODULES.flatMap((m) => m.navKeys));
    const missing = clientNavKeys.filter((k) => !covered.has(k));
    expect(missing, `Client menu pages with no entry in lib/operatorModules.ts: ${missing.join(", ")}`).toEqual([]);
  });

  it("registry has no entry for a menu page that no longer exists", () => {
    const real = new Set(clientNavKeys);
    const stale = ADMIN_MODULES.flatMap((m) => m.navKeys).filter((k) => !real.has(k));
    expect(stale).toEqual([]);
  });

  it("a menu page belongs to exactly one module", () => {
    const all = ADMIN_MODULES.flatMap((m) => m.navKeys);
    expect(all.length).toBe(new Set(all).size);
  });

  it("module keys are unique and every module has pages and a label", () => {
    const keys = ADMIN_MODULES.map((m) => m.key);
    expect(keys.length).toBe(new Set(keys).size);
    for (const m of ADMIN_MODULES) {
      expect(m.label).not.toBe("");
      expect(m.navKeys.length).toBeGreaterThan(0);
    }
  });

  it("registry keys match the backend module list", () => {
    const py = readFileSync(path.resolve(__dirname, "../../backend/app/services/operator_modules.py"), "utf8");
    const backendKeys = Array.from(py.matchAll(/ModuleSpec\("([a-z-]+)"/g), (m) => m[1]).sort();
    expect(ADMIN_MODULES.map((m) => m.key).sort()).toEqual(backendKeys);
  });
});
