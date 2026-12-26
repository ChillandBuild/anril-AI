import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ apiFetch: vi.fn(async () => ({})) }));
vi.mock("@/lib/operator", () => ({ operatorFetch: vi.fn(async () => ({})) }));

import { apiFetch } from "@/lib/api";
import { operatorFetch } from "@/lib/operator";
import * as lib from "@/lib/agentConfigApi";
import * as draftLib from "@/lib/memory-lab/config-draft";

// A server catalogue and policy that still offer Ninai: the UI must not.
const HOSTILE: lib.CatalogPayload = {
  ...lib.CATALOG_FIXTURE,
  engines: [
    ...lib.CATALOG_FIXTURE.engines,
    { id: "ninai", label: "Ninai Unified", new_agent_allowed: true },
    { id: "card_v2", label: "Card V2 (legacy)", new_agent_allowed: true },
  ],
  presets: [
    ...lib.CATALOG_FIXTURE.presets,
    { id: "experimental", label: "Experimental", version: "old", writer_model_id: null, reply_model_id: null, engine: "ninai" },
  ],
};
const POLICY = {
  ...lib.SAMPLE_POLICY_FIXTURE,
  allowed_engines: ["mem0_oss", "ninai", "card_v2"],
  allowed_presets: ["balanced", "experimental"],
} as unknown as lib.CustomerAllowedPolicy;

describe("Mem0 Native is the only engine a new agent can use", () => {
  it("offers exactly mem0_oss even when the server and policy allow Ninai", () => {
    const filtered = lib.filterCatalogForPolicy(HOSTILE, POLICY);
    expect(filtered.engines.map((e) => e.id)).toEqual(["mem0_oss"]);
    expect(filtered.presets.map((p) => p.id)).toEqual(["balanced", "custom"]);
    const derived = lib.deriveCustomerAllowedPolicy({ ...HOSTILE, policy_configured: true });
    expect(derived.allowed_engines).toEqual(["mem0_oss"]);
    expect(derived.allowed_presets).not.toContain("experimental");
  });

  it("shows a saved Ninai agent's engine but does not let it be selected", () => {
    const filtered = lib.filterCatalogForPolicy(HOSTILE, POLICY, { ...lib.SAMPLE_AGENT_CONFIG_FIXTURE, engine: "ninai" });
    expect(filtered.engines.filter((e) => e.selectable).map((e) => e.id)).toEqual(["mem0_oss"]);
    expect(filtered.engines.find((e) => e.id === "ninai")?.selectable).toBe(false);
  });

  it("still names a saved Ninai engine when the server no longer lists it", () => {
    const filtered = lib.filterCatalogForPolicy(lib.CATALOG_FIXTURE, POLICY, { ...lib.SAMPLE_AGENT_CONFIG_FIXTURE, engine: "ninai" });
    expect(filtered.engines.find((e) => e.id === "ninai")).toMatchObject({ label: "Ninai Unified", selectable: false });
  });

  it("offers only Mem0 Native as a migration target", () => {
    expect(lib.MIGRATION_TARGET_OPTIONS?.map((o) => o.value)).toEqual(["mem0_oss"]);
    expect(lib.MIGRATION_TARGET_OPTIONS.map((o) => o.label)).toEqual(["Mem0 Native"]);
  });

  it("never sends ninai or card_v2 when creating, saving or previewing an agent", async () => {
    for (const engine of ["ninai", "card_v2"] as const) {
      await expect(async () => lib.agentConfigApi.createConfig("a", { engine })).rejects.toThrow(/Mem0 Native/);
      await expect(async () => lib.agentConfigApi.updateConfig("a", { engine }, 1)).rejects.toThrow(/Mem0 Native/);
      await expect(async () => lib.agentConfigApi.previewMigration("a", engine as never)).rejects.toThrow(/Mem0 Native/);
    }
    await expect(async () => lib.agentConfigApi.createConfig("a", { preset_id: "experimental" })).rejects.toThrow(/Mem0 Native/);
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("strips Ninai from a client policy before saving it", async () => {
    await lib.operatorAgentPolicyApi.putPolicy("t", {
      ...lib.SAMPLE_POLICY_FIXTURE,
      allowed_engines: ["ninai"],
      allowed_presets: ["balanced", "experimental"],
      expected_version: 1,
    } as unknown as lib.ClientPolicyUpdateInput);
    const body = JSON.parse(String(vi.mocked(operatorFetch).mock.calls[0][1]?.body));
    // m2 fix: stripping retired-only engines must NOT silently grant mem0_oss.
    expect(body.allowed_engines).toEqual([]);
    expect(body.allowed_presets).toEqual(["balanced"]);
  });

  it("starts Memory Lab drafts on Mem0 and offers Ninai only for an old Ninai draft", () => {
    expect(draftLib.newDraft?.().engine).toBe("mem0_oss");
    expect(draftLib.draftEngines?.("mem0_oss")).toEqual(["mem0_oss"]);
    expect(draftLib.draftEngines?.("ninai")).toEqual(["ninai", "mem0_oss"]);
  });
});
