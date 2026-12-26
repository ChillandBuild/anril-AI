import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: {} }) }));

import {
  CATALOG_FIXTURE, SAMPLE_AGENT_CONFIG_FIXTURE as CONFIG, SAMPLE_EFFECTIVE_CONFIG_FIXTURE as EFFECTIVE,
  buildConsequentialChangeDiff, detectMissingPrerequisites, type CatalogPayload,
} from "@/lib/agentConfigApi";

const BANNED = /credential|\broutes?\b|dispatch|isolation|\bdims\b|embedding dim|verified|verification|Release B|Mem0 OSS|mem0_oss|gemini-embedding|[a-z]+\/[a-z0-9.-]+|_/i;

const REASONS = [
  "client_policy_missing", "writer_model_not_chosen", "writer_model_retired:openai/gpt-6-luna",
  "reply_model_blocked:openai/gpt-6-luna", "writer_model_blocked:vendor/gone",
  "embedding:missing_credential:direct_google:anril_managed", "embedding:missing_credential:google_byok:customer_byok",
  "embedding:credential_isolation_unverified:google_byok", "reply:missing_credential:openrouter:customer_byok",
  "writer:missing_credential:openrouter_standard:anril_managed", "reply_model_not_allowed:openai/gpt-6-luna",
  "writer_model_not_allowed:vendor/gone", "engine_not_allowed:mem0_oss", "budget_limit_reached", "something_new:vendor/x",
];

const text = (n: { title: string; detail: string; fixHint: string }) => `${n.title} ${n.detail} ${n.fixHint}`;

describe("what a business reads about a problem", () => {
  it.each(REASONS)("%s is in plain words and keeps its code", (reason) => {
    const [notice] = detectMissingPrerequisites({ ...EFFECTIVE, unavailable_reasons: [reason] }, { catalog: CATALOG_FIXTURE });
    expect(text(notice)).not.toMatch(BANNED);
    expect(notice.code).toBe(reason.includes("_blocked:") ? "blocked_model" : reason);
  });

  it("names the model by its display name", () => {
    const [notice] = detectMissingPrerequisites(
      { ...EFFECTIVE, unavailable_reasons: ["reply_model_not_allowed:openai/gpt-6-luna"] }, { catalog: CATALOG_FIXTURE });
    expect(notice.detail).toContain("GPT-6 Luna");
  });

  it("covers a blocked saved model found in the catalogue", () => {
    const catalog: CatalogPayload = {
      ...CATALOG_FIXTURE,
      models: CATALOG_FIXTURE.models.map((m) => (m.model_id === CONFIG.reply_model_id ? { ...m, verification_status: "blocked" } : m)),
    };
    const [notice] = detectMissingPrerequisites(EFFECTIVE, { catalog, config: CONFIG });
    expect(text(notice)).not.toMatch(BANNED);
  });

  it("describes changes in plain words", () => {
    const catalog: CatalogPayload = {
      ...CATALOG_FIXTURE,
      engines: CATALOG_FIXTURE.engines.map((e) => (e.id === "mem0_oss" ? { ...e, label: "Mem0 OSS Native" } : e)),
    };
    const diffs = buildConsequentialChangeDiff(
      { ...CONFIG, reply_model_id: "vendor/gone" },
      { ...CONFIG, engine: "ninai", memory_enabled: false, sharing_enabled: true },
      catalog,
    );
    const on = buildConsequentialChangeDiff({ ...CONFIG, memory_enabled: false }, CONFIG, catalog);
    for (const d of [...diffs, ...on]) expect(`${d.label} ${d.from} ${d.to} ${d.consequence}`).not.toMatch(BANNED);
  });
});
