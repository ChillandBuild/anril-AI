import { readFileSync } from "node:fs";
import { join } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));

import { CATALOG_FIXTURE, SAMPLE_POLICY_FIXTURE, buildClientPolicyUpdate } from "@/lib/agentConfigApi";
import { defaultPolicyDraft } from "./AgentPolicyPanel";
import { PolicyModelsTable, POLICY_PERMISSIONS, emptyAllowedNote } from "./PolicyModelsTable";

const FORM = {
  expectedVersion: 1, dailyLimitUsdPico: null, monthlyLimitUsdPico: null, emergencyAllowanceUsdPico: 0,
  alertThresholdsPct: [80], alertChannels: [],
};

const [first, second] = CATALOG_FIXTURE.models;
const models = [
  { ...first, display_name: "Open One", verification_status: "unverified" as const, can_reply: true, can_write: true },
  { ...second, display_name: "Stopped One", verification_status: "blocked" as const, can_reply: true, can_write: true },
];
const html = renderToStaticMarkup(
  <PolicyModelsTable models={models} allowedReply={[]} allowedWriter={[second.model_id]} onToggle={() => {}} />,
);
const box = (label: string) => html.match(new RegExp(`<input[^>]*aria-label="${label}"[^>]*>`))![0];

describe("operator model list", () => {
  it("has no checked or unchecked labels", () => {
    expect(html).not.toMatch(/verified|verification|evaluat/i);
  });

  it("never lets a blocked model be picked, but lets a saved one be removed", () => {
    expect(box("Allow Stopped One as reply model")).toContain('disabled=""');
    expect(box("Allow Stopped One as writer model")).not.toContain('disabled=""');
    expect(box("Allow Open One as reply model")).not.toContain('disabled=""');
    expect(html).toContain("Blocked");
  });
});

describe("saved opt-in value", () => {
  it("still goes out unchanged when the policy is saved", () => {
    const draft = { ...SAMPLE_POLICY_FIXTURE, allow_unverified_models: true };
    expect(buildClientPolicyUpdate(draft, FORM).allow_unverified_models).toBe(true);
  });
});

describe("operator policy screen", () => {
  // The one place the old engine name may appear is the call that renames it.
  const panel = readFileSync(join(__dirname, "AgentPolicyPanel.tsx"), "utf8").replaceAll('replace("Mem0 OSS", "Mem0")', "");

  it("offers no unverified opt-in and no default preset", () => {
    expect(POLICY_PERMISSIONS.map(([key]) => key)).not.toContain("allow_unverified_models");
    expect(panel).not.toMatch(/Unverified model|Unverified —|is_default|Mem0 OSS|Release B/);
    expect(panel).not.toContain('"allow_unverified_models"');
  });
});

describe("a client with no saved policy", () => {
  it("has nothing ticked", () => {
    const draft = defaultPolicyDraft("t");
    expect([draft.allowed_reply_models, draft.allowed_writer_models, draft.allowed_engines, draft.allowed_presets])
      .toEqual([[], [], [], []]);
    expect(draft.provider_routes.embedding).toBeTruthy();
    expect(draft.settings_enabled).toBe(false);
    expect(draft.runtime_enabled).toBe(false);
  });

  it("says which empty lists stop agents being created", () => {
    expect(emptyAllowedNote([], "reply model")).toBe("No reply model is ticked, so this client can't create agents yet.");
    expect(emptyAllowedNote(["x"], "reply model")).toBeNull();
    const panel = readFileSync(join(__dirname, "AgentPolicyPanel.tsx"), "utf8");
    for (const list of ["allowed_reply_models", "allowed_writer_models", "allowed_engines"]) {
      expect(panel).toContain(`emptyAllowedNote(draft.${list}`);
    }
  });
});
