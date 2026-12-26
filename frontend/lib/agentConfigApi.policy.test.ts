import { beforeEach, describe, expect, it, vi } from "vitest";

const operatorFetch = vi.fn();
vi.mock("@/lib/operator", () => ({ operatorFetch: (...args: unknown[]) => operatorFetch(...args) }));

import {
  ROLLOUT_COPY,
  SAMPLE_POLICY_FIXTURE,
  buildClientPolicyUpdate,
  operatorAgentPolicyApi,
  type ClientPolicyUpdateInput,
} from "./agentConfigApi";

const sentBody = () => JSON.parse(operatorFetch.mock.calls[0][1].body as string);

function input(extra: Partial<ClientPolicyUpdateInput>): ClientPolicyUpdateInput {
  const rest: Partial<typeof SAMPLE_POLICY_FIXTURE> = { ...SAMPLE_POLICY_FIXTURE };
  for (const key of ["tenant_id", "policy_version", "updated_by", "updated_at", "configured",
    "release_b_rollout_enabled"] as const) delete rest[key];
  return { ...(rest as ClientPolicyUpdateInput), expected_version: SAMPLE_POLICY_FIXTURE.policy_version, ...extra };
}

describe("AI policy rollout field", () => {
  beforeEach(() => operatorFetch.mockReset().mockResolvedValue({}));

  it("sends the value on save", async () => {
    await operatorAgentPolicyApi.putPolicy("t1", input({ release_b_rollout_enabled: true }));
    expect(sentBody()).toMatchObject({ release_b_rollout_enabled: true });
  });

  it("leaves the key out when unset, so the server keeps the saved value", async () => {
    await operatorAgentPolicyApi.putPolicy("t1", input({ release_b_rollout_enabled: undefined }));
    expect(sentBody()).not.toHaveProperty("release_b_rollout_enabled");
  });

  it("has plain copy for the rollout switch", () => {
    for (const t of [ROLLOUT_COPY.label, ROLLOUT_COPY.helper]) {
      expect(t.length).toBeGreaterThan(0);
      expect(t).not.toMatch(/aira/i);
    }
  });
});

// What the Operator Console panel saves: the loaded policy, edited, turned into the PUT body.
describe("policy panel save body", () => {
  const form = {
    expectedVersion: 4, dailyLimitUsdPico: null, monthlyLimitUsdPico: null, emergencyAllowanceUsdPico: 0,
    alertThresholdsPct: [80], alertChannels: [],
  };
  const body = (draft: Partial<typeof SAMPLE_POLICY_FIXTURE>) =>
    JSON.parse(JSON.stringify(buildClientPolicyUpdate({ ...SAMPLE_POLICY_FIXTURE, ...draft }, form)));

  it("keeps the saved rollout value when another field changes", () => {
    expect(body({ release_b_rollout_enabled: true, allow_small_talk: true }))
      .toMatchObject({ release_b_rollout_enabled: true, allow_small_talk: true, expected_version: 4 });
  });

  it("leaves it out when the loaded policy has none, so the server keeps its value", () => {
    expect(body({ release_b_rollout_enabled: undefined })).not.toHaveProperty("release_b_rollout_enabled");
  });

  it("saves independent access controls and defaults missing values off", () => {
    expect(body({ settings_enabled: true, runtime_enabled: false })).toMatchObject({ settings_enabled: true, runtime_enabled: false });
    expect(body({ settings_enabled: undefined, runtime_enabled: undefined })).toMatchObject({ settings_enabled: false, runtime_enabled: false });
  });

  it("preserves existing customer funding on unrelated saves", () => {
    expect(body({ default_funding_source: "customer_byok", credit_fallback_enabled: false, credit_fallback_sources: ["customer_byok"] }))
      .toMatchObject({ default_funding_source: "customer_byok", credit_fallback_enabled: false, credit_fallback_sources: ["customer_byok"] });
  });

  it("never sends the read-only fields or turns sharing on", () => {
    const sent = body({ allow_sharing: true });
    expect(sent.allow_sharing).toBe(false);
    for (const key of ["tenant_id", "policy_version", "updated_by", "updated_at", "configured"]) {
      expect(sent).not.toHaveProperty(key);
    }
  });
});
