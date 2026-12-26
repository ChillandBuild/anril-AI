import { describe, expect, it, vi } from "vitest";
import type { Companion } from "@/lib/api";
import {
  CATALOG_FIXTURE,
  CATALOG_VERSION,
  PRESET_VERSION,
  agentCreateReadiness,
  agentPickerOptions,
  createRefusalMessage,
  suggestedPresetForLanguage,
  FIXED_EMBEDDING_DIMS,
  FIXED_EMBEDDING_MODEL,
  SAMPLE_AGENT_CONFIG_FIXTURE,
  SAMPLE_EFFECTIVE_CONFIG_FIXTURE,
  SAMPLE_MIGRATION_PREVIEW_FIXTURE,
  SAMPLE_POLICY_FIXTURE,
  UNITS_PER_USD,
  applyPreset,
  buildConsequentialChangeDiff,
  classifyPreset,
  containsPlaintextSecret,
  deriveCustomerAllowedPolicy,
  detectMissingPrerequisites,
  filterCatalogForPolicy,
  findSecretViolation,
  isConflictError,
  isLegacyPinned,
  maskSecretValue,
  operatorAgentPolicyApi,
  parseConflictError,
  patchFromAgentConfig,
  picoToUsdString,
  toSafeCredentialDisplay,
  usdStringToPico,
  withoutRetiredEngines,
  type AgentConfig,
  type CatalogPayload,
  type EffectiveConfig,
} from "@/lib/agentConfigApi";
import { changedFields, isLegacyCompanion } from "./characterForm";

describe("catalog inventory matches backend config_catalog.py", () => {
  it("contains exactly 14 reply models, 9 writer models, and 7 presets", () => {
    expect(CATALOG_FIXTURE.models.filter((m) => m.can_reply)).toHaveLength(14);
    expect(CATALOG_FIXTURE.models.filter((m) => m.can_write).map((m) => m.model_id)).toEqual([
      "deepseek/deepseek-v4.1-flash-1214",
      "openai/gpt-6-luna",
      "google/gemini-3.5-flash-lite",
      "anthropic/claude-haiku-5.5",
      "meta/muse-ember-1.1",
      "meta/muse-glimmer-1.5",
      "qwen/qwen3.8-27b",
      "thinkingmachines/inkling-2-small",
      "thinkingmachines/inkling-2-mini",
    ]);
    expect(CATALOG_FIXTURE.models.find((m) => m.model_id === "qwen/qwen3.8-27b")?.key).toBe("qwen3.8-27b");
    expect([CATALOG_VERSION, PRESET_VERSION]).toEqual(["2026-12-25.v1", "2026-12-25.v1"]);
    expect(CATALOG_FIXTURE.presets).toHaveLength(7);
  });

  it("keeps Gemini 3.1 Flash Lite reply-only and GPT-6 Luna on standard tier (never Flex)", () => {
    const g31 = CATALOG_FIXTURE.models.find((m) => m.model_id === "google/gemini-3.1-flash-lite");
    expect(g31?.can_reply).toBe(true);
    expect(g31?.can_write).toBe(false);

    const luna = CATALOG_FIXTURE.models.find((m) => m.model_id === "openai/gpt-6-luna");
    expect(luna?.service_tier).toBe("default");
    expect(luna?.service_tier).not.toBe("flex");
  });

  it("fixes embedding target to gemini-embedding-2 at 768 dims and pre-picks nothing", () => {
    expect(CATALOG_FIXTURE.embedding.model_id).toBe(FIXED_EMBEDDING_MODEL);
    expect(CATALOG_FIXTURE.embedding.dimensions).toBe(FIXED_EMBEDDING_DIMS);
    expect(CATALOG_FIXTURE.embedding.default_route).toBe("direct_google");
    expect(SAMPLE_POLICY_FIXTURE.provider_routes.embedding).toBe("direct_google");
    expect(SAMPLE_EFFECTIVE_CONFIG_FIXTURE.embedding_route).toBe("direct_google");
    expect(SAMPLE_POLICY_FIXTURE.provider_routes.google).toBe("google_byok");
    expect(JSON.stringify(CATALOG_FIXTURE)).not.toMatch(/default_reply|default_writer|is_default|"defaults"|Default (reply|writer|for)/);
    expect(CATALOG_FIXTURE.suggested_presets).toEqual({ "ta-en": "companion", ta: "tamil_specialist", en: "balanced" });
  });
});

describe("preset-to-custom switching", () => {
  it("keeps balanced when engine and both models match the preset", () => {
    expect(
      classifyPreset({
        preset_id: "balanced",
        engine: "mem0_oss",
        writer_model_id: "openai/gpt-6-luna",
        reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
      }),
    ).toBe("balanced");
  });

  it("switches to custom immediately when reply model, writer model, or engine changes", () => {
    expect(
      classifyPreset({
        preset_id: "balanced",
        engine: "mem0_oss",
        writer_model_id: "openai/gpt-6-luna",
        reply_model_id: "google/gemini-3.8-flash",
      }),
    ).toBe("custom");
    expect(
      classifyPreset({
        preset_id: "balanced",
        engine: "mem0_oss",
        writer_model_id: "deepseek/deepseek-v4.1-flash-1214",
        reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
      }),
    ).toBe("custom");
    expect(
      classifyPreset({
        preset_id: "balanced",
        engine: "ninai",
        writer_model_id: "openai/gpt-6-luna",
        reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
      }),
    ).toBe("custom");
  });

  it("keeps experimental on ninai and flips to custom if moved off ninai", () => {
    // The server no longer lists this preset; a historical catalogue still classifies the same way.
    const catalog = {
      ...CATALOG_FIXTURE,
      presets: [
        ...CATALOG_FIXTURE.presets,
        { id: "experimental" as const, label: "Experimental", version: "old", writer_model_id: null, reply_model_id: null, engine: "ninai" as const },
      ],
    };
    expect(
      classifyPreset({
        catalog,
        preset_id: "experimental",
        engine: "ninai",
        writer_model_id: "anthropic/claude-haiku-5.5",
        reply_model_id: "google/gemini-3.8-flash",
      }),
    ).toBe("experimental");
    expect(
      classifyPreset({
        catalog,
        preset_id: "experimental",
        engine: "mem0_oss",
        writer_model_id: "anthropic/claude-haiku-5.5",
        reply_model_id: "google/gemini-3.8-flash",
      }),
    ).toBe("custom");
  });

  it("applyPreset resets specialised writers when selecting a concrete single-writer preset", () => {
    const ninaiCfg: AgentConfig = {
      ...SAMPLE_AGENT_CONFIG_FIXTURE,
      engine: "ninai",
      preset_id: "experimental",
      writer_mode: "specialised",
      writer_model_id: null,
      specialised_writers: {
        semantic: "openai/gpt-6-luna",
        episodic: "anthropic/claude-haiku-5.5",
        procedural: "openai/gpt-6-luna",
      },
      extraction_timing: { mode: "hybrid_batch", batch_size: null, inactivity_seconds: null, max_delay_seconds: null },
    };

    const applied = applyPreset(ninaiCfg, "claude");
    expect(applied.preset_id).toBe("claude");
    expect(applied.engine).toBe("mem0_oss");
    expect(applied.writer_mode).toBe("single");
    expect(applied.writer_model_id).toBe("anthropic/claude-haiku-5.5");
    expect(applied.reply_model_id).toBe("anthropic/claude-sonnet-5.5");
    expect(applied.specialised_writers).toBeNull();
    expect(applied.extraction_timing.mode).toBe("per_exchange");
  });
});

describe("permission filtering", () => {
  it("shows only authorised models, engines, and presets to customers", () => {
    const filtered = filterCatalogForPolicy(CATALOG_FIXTURE, {
      ...SAMPLE_POLICY_FIXTURE,
      allowed_reply_models: ["deepseek/deepseek-v4.1-flash-1214"],
      allowed_writer_models: ["openai/gpt-6-luna"],
      allowed_engines: ["mem0_oss"],
      allowed_presets: ["balanced"],
      allow_small_talk: false,
      allow_sharing: false,
      allow_fallbacks: false,
      allow_advanced_timing: false,
      allow_specialised_writers: false,
      allow_retention_edit: false,
    });

    expect(filtered.replyModels.map((m) => m.model_id)).toEqual(["deepseek/deepseek-v4.1-flash-1214"]);
    expect(filtered.writerModels.map((m) => m.model_id)).toEqual(["openai/gpt-6-luna"]);
    expect(filtered.engines.map((e) => e.id)).toEqual(["mem0_oss"]);
    expect(filtered.presets.map((p) => p.id)).toEqual(["balanced", "custom"]);
    expect(filtered.restrictedFields).toContain("Small-talk routing");
    expect(filtered.restrictedFields).toContain("Cross-agent memory sharing");
    expect(filtered.restrictedFields).toContain("Fallback chains");
  });

  it("keeps a currently saved model visible and flagged instead of silently substituting", () => {
    const filtered = filterCatalogForPolicy(
      CATALOG_FIXTURE,
      {
        ...SAMPLE_POLICY_FIXTURE,
        allowed_reply_models: ["google/gemini-3.8-flash"],
      },
      {
        ...SAMPLE_AGENT_CONFIG_FIXTURE,
        reply_model_id: "deepseek/deepseek-v4.1-flash-1214",
      },
    );

    const savedOption = filtered.replyModels.find((m) => m.model_id === "deepseek/deepseek-v4.1-flash-1214");
    expect(savedOption).toBeDefined();
    expect(savedOption?.deprecatedByPolicy).toBe(true);
    const allowedOption = filtered.replyModels.find((m) => m.model_id === "google/gemini-3.8-flash");
    expect(allowedOption?.deprecatedByPolicy).toBe(false);
  });
});

describe("missing embedding prerequisite notice", () => {
  it("reports missing Google BYOK embedding route clearly without silent substitution", () => {
    const eff: EffectiveConfig = {
      ...SAMPLE_EFFECTIVE_CONFIG_FIXTURE,
      mode: "configuration_required",
      embedding_funding_source: null,
      unavailable_reasons: ["embedding:missing_credential:google_byok:customer_byok"],
    };

    const notices = detectMissingPrerequisites(eff);
    expect(notices).toHaveLength(1);
    expect(notices[0].severity).toBe("error");
    expect(notices[0].title).toBe("Memory is not turned on yet");
    expect(notices[0].detail).toContain("can't save or look up memories");
    expect(notices[0].fixHint).toBe("Ask Anril to turn this on.");
  });

  it("maps isolation unverified, missing reply cred, and budget limit", () => {
    const eff: EffectiveConfig = {
      ...SAMPLE_EFFECTIVE_CONFIG_FIXTURE,
      mode: "configuration_required",
      dispatch_allowed: false,
      unavailable_reasons: [
        "embedding:credential_isolation_unverified:google_byok",
        "reply:missing_credential:openrouter:customer_byok",
        "budget_limit_reached",
      ],
    };

    const notices = detectMissingPrerequisites(eff);
    expect(notices.map((n) => n.severity)).toEqual(["error", "error", "error"]);
    expect(notices[0].title).toBe("Memory is not turned on yet");
    expect(notices[1].title).toContain("Reply model not turned on");
    expect(notices[2].title).toContain("Spending safety limit");
  });
});

describe("consequential change preview diff", () => {
  it("flags engine switch, memory toggle, sharing, and retention changes as high impact", () => {
    const before = SAMPLE_AGENT_CONFIG_FIXTURE;
    const after: AgentConfig = {
      ...before,
      engine: "ninai",
      memory_enabled: false,
      reply_model_id: "google/gemini-3.8-flash",
      sharing_enabled: true,
      retention_memory_days: 30,
      retention_chat_days: 14,
      small_talk_enabled: true,
      small_talk_model_id: "google/gemini-3.1-flash-lite",
      reply_fallback_chain: ["anthropic/claude-sonnet-5.5"],
    };

    const diffs = buildConsequentialChangeDiff(before, after, CATALOG_FIXTURE);
    const byField = Object.fromEntries(diffs.map((d) => [d.field, d]));
    expect(byField.engine.impact).toBe("high");
    expect(byField.engine.consequence).toContain("migration preview");
    expect(byField.memory_enabled.impact).toBe("high");
    expect(byField.sharing_enabled.impact).toBe("high");
    expect(byField.retention_memory_days.impact).toBe("high");
    expect(byField.retention_chat_days.impact).toBe("high");
    expect(byField.reply_model_id.impact).toBe("medium");
    expect(byField.small_talk.impact).toBe("medium");
    expect(byField.reply_fallback_chain.impact).toBe("medium");
  });

  it("produces an empty patch and diff when nothing changed", () => {
    expect(patchFromAgentConfig(SAMPLE_AGENT_CONFIG_FIXTURE, { ...SAMPLE_AGENT_CONFIG_FIXTURE })).toEqual({});
    expect(buildConsequentialChangeDiff(SAMPLE_AGENT_CONFIG_FIXTURE, { ...SAMPLE_AGENT_CONFIG_FIXTURE })).toEqual([]);
  });
});

describe("legacy agent preservation", () => {
  const legacyCompanion: Companion = {
    id: "legacy-1",
    name: "Support Helper",
    industry: "general",
    role: "Answers questions",
    backstory: "",
    speaking_style: "",
    sample_lines: [],
    goals: [],
    temperament: "",
    default_mood: "calm",
    language: "en",
    model: "google/gemini-3.1-flash-lite",
    rules: [],
    knowledge_tag_id: null,
    knowledge_collection_id: null,
    own_reasoning: true,
    memory_level: 1,
    memory_engine: "card",
    history_messages: 10,
    privacy_mode: "A",
    status: "draft",
  };

  it("identifies legacy_pinned effective mode and card companions as legacy", () => {
    const legacyEff: EffectiveConfig = {
      ...SAMPLE_EFFECTIVE_CONFIG_FIXTURE,
      mode: "legacy_pinned",
      engine: "card",
      config_version: 0,
    };
    expect(isLegacyPinned(legacyEff, null)).toBe(true);
    expect(isLegacyPinned(SAMPLE_EFFECTIVE_CONFIG_FIXTURE, SAMPLE_AGENT_CONFIG_FIXTURE)).toBe(false);
    expect(isLegacyCompanion(legacyCompanion)).toBe(true);
  });

  it("keeps legacy characterForm.changedFields behavior unchanged", () => {
    expect(changedFields(legacyCompanion, { ...legacyCompanion })).toEqual({});
    expect(changedFields(legacyCompanion, { ...legacyCompanion, default_mood: "warm" })).toEqual({ default_mood: "warm" });
    expect(SAMPLE_MIGRATION_PREVIEW_FIXTURE.dry_run).toBe(true);
  });
});

describe("secret masking and zero plaintext key exposure", () => {
  it("masks key hints to the last 4 characters only", () => {
    expect(maskSecretValue("sk-or-v1-1234567890abcd")).toBe("...abcd");
    expect(maskSecretValue("9876")).toBe("...9876");
    expect(maskSecretValue("ab")).toBe("****");
    expect(maskSecretValue("")).toBe("****");
  });

  it("rejects plaintext API key patterns and forbidden secret field names", () => {
    expect(containsPlaintextSecret("sk-1234567890abcdef")).toBe(true);
    expect(containsPlaintextSecret("AIzaSyA1234567890abcdef")).toBe(true);
    expect(containsPlaintextSecret("Bearer eyJhbGciOiJIUzI1NiJ9")).toBe(true);
    expect(containsPlaintextSecret("vault://tenant-demo/openrouter")).toBe(false);

    expect(findSecretViolation({ api_key: "foo" })).toContain("forbidden");
    expect(findSecretViolation({ nested: { secret: "x" } })).toContain("forbidden");
    expect(findSecretViolation({ language: "sk-1234567890abcdef" })).toContain("Plaintext credential");
    expect(findSecretViolation(SAMPLE_AGENT_CONFIG_FIXTURE)).toBeNull();
  });

  it("strips secret_ref and any raw secret fields from display records", () => {
    const safe = toSafeCredentialDisplay({
      id: "cred-1",
      tenant_id: "tenant-demo",
      owner_type: "customer_byok",
      provider: "openrouter",
      route_id: "google_byok",
      secret_ref: "vault://tenant-demo/secret-pointer",
      api_key: "sk-should-never-appear-123456",
      masked_tail: "sk-should-never-appear-1234",
      workspace_tag: "prod",
      isolation_verified: true,
      status: "active",
      created_at: "2026-12-23T00:00:00Z",
      revoked_at: null,
    });

    expect(safe.masked_tail).toBe("...1234");
    expect("secret_ref" in safe).toBe(false);
    expect("api_key" in safe).toBe(false);
    expect(JSON.stringify(safe)).not.toContain("should-never-appear");
    expect(JSON.stringify(safe)).not.toContain("vault://");
  });
});

describe("API 409 conflict mapping and spend unit conversion", () => {
  it("recognizes HTTP 409 and stale version conflict errors", () => {
    const err409 = Object.assign(new Error("Stale config_version: expected 1, current is 2."), { status: 409 });
    expect(isConflictError(err409)).toBe(true);
    const parsed = parseConflictError(err409, "agent AI settings");
    expect(parsed).toEqual({
      isConflict: true,
      status: 409,
      message: "Stale config_version: expected 1, current is 2.",
    });

    const errMsgOnly = new Error("Stale policy_version: expected 3, current is 4");
    expect(isConflictError(errMsgOnly)).toBe(true);
    expect(isConflictError(new Error("Network error"))).toBe(false);
    expect(parseConflictError(new Error("Not found"))).toBeNull();
  });

  it("converts USD strings cleanly to picodollars and back", () => {
    expect(usdStringToPico("10")).toBe(10 * UNITS_PER_USD);
    expect(usdStringToPico("2.5")).toBe(2.5 * UNITS_PER_USD);
    expect(usdStringToPico("")).toBeNull();
    expect(picoToUsdString(10 * UNITS_PER_USD)).toBe("10");
    expect(picoToUsdString(2.5 * UNITS_PER_USD)).toBe("2.50");
    expect(picoToUsdString(null)).toBe("");
  });

  it("keeps existing sub-cent spending limits exact when saving access changes", () => {
    for (const limit of [1, 4_000_000_000, 1_239_000_000_000, 8_999_999_999_999_997]) {
      expect(usdStringToPico(picoToUsdString(limit))).toBe(limit);
    }
  });
});

describe("blocked model safeguards, with no verified/unverified gate", () => {
  it("shows no verification wording for a stale unverified reason from the server", () => {
    const notices = detectMissingPrerequisites({
      ...SAMPLE_EFFECTIVE_CONFIG_FIXTURE,
      unavailable_reasons: [
        "reply_model_unverified:google/gemini-3.8-flash",
        "writer_model_unverified:qwen/qwen3.8-27b",
        "unverified_model",
      ],
    });
    expect(notices).toEqual([]);
  });

  it("does not warn about a model just because it is unverified", () => {
    const notices = detectMissingPrerequisites(SAMPLE_EFFECTIVE_CONFIG_FIXTURE, {
      catalog: CATALOG_FIXTURE,
      config: { ...SAMPLE_AGENT_CONFIG_FIXTURE, reply_model_id: "google/gemini-3.8-flash" },
      allowedPolicy: { allow_unverified_models: false },
    });
    expect(notices).toEqual([]);
  });

  it("lets unverified models be picked, and never a blocked one", () => {
    const catalogWithBlocked: CatalogPayload = {
      ...CATALOG_FIXTURE,
      models: CATALOG_FIXTURE.models.map((m) =>
        m.model_id === "qwen/qwen3.8-27b" ? { ...m, verification_status: "blocked" } : m,
      ),
    };
    for (const allow of [false, true]) {
      const filtered = filterCatalogForPolicy(catalogWithBlocked, {
        ...SAMPLE_POLICY_FIXTURE,
        allowed_reply_models: ["google/gemini-3.8-flash", "qwen/qwen3.8-27b"],
        allow_unverified_models: allow,
      });
      const open = filtered.replyModels.find((m) => m.model_id === "google/gemini-3.8-flash");
      const blocked = filtered.replyModels.find((m) => m.model_id === "qwen/qwen3.8-27b");
      expect(open).toMatchObject({ selectable: true, selectionBlockReason: null });
      expect(blocked).toMatchObject({ selectable: false, blocked: true });
    }
    const notices = detectMissingPrerequisites(SAMPLE_EFFECTIVE_CONFIG_FIXTURE, {
      catalog: catalogWithBlocked,
      config: { ...SAMPLE_AGENT_CONFIG_FIXTURE, reply_model_id: "qwen/qwen3.8-27b" },
    });
    expect(notices.map((n) => n.code)).toEqual(["blocked_model"]);
    expect(JSON.stringify(notices)).not.toMatch(/verif/i);
  });

  it("derives empty allowlists when customer catalog reports policy_configured=false", () => {
    const derived = deriveCustomerAllowedPolicy({
      ...CATALOG_FIXTURE,
      policy_configured: false,
    });
    expect(derived.allowed_reply_models).toEqual([]);
    expect(derived.allowed_writer_models).toEqual([]);
    expect(derived.allowed_engines).toEqual([]);
    expect(derived.allow_unverified_models).toBe(false);
  });

  it("rejects raw secret patterns in both secret_ref and workspace_tag before any API call", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    await expect(
      operatorAgentPolicyApi.addCredentialRef("tenant-demo", {
        owner_type: "customer_byok",
        provider: "openrouter",
        route_id: "openrouter",
        secret_ref: "sk-live-secret-1234567890",
        masked_tail: "7890",
        workspace_tag: "prod",
        isolation_verified: true,
      }),
    ).rejects.toThrow(/Plaintext credential/);

    await expect(
      operatorAgentPolicyApi.addCredentialRef("tenant-demo", {
        owner_type: "customer_byok",
        provider: "openrouter",
        route_id: "openrouter",
        secret_ref: "vault://tenant-demo/openrouter",
        masked_tail: "7890",
        workspace_tag: "AIzaSyFakeKeyValue1234567890",
        isolation_verified: true,
      }),
    ).rejects.toThrow(/workspace_tag/);

    expect(fetchSpy).not.toHaveBeenCalled();
    fetchSpy.mockRestore();
  });
});

describe("withoutRetiredEngines (m2)", () => {
  it("leaves allowed_engines empty when a policy only listed retired engines", () => {
    const cleaned = withoutRetiredEngines({
      ...SAMPLE_POLICY_FIXTURE,
      allowed_engines: ["ninai", "card_v2"],
      allowed_presets: ["balanced", "experimental"],
    });
    expect(cleaned.allowed_engines).toEqual([]);
    expect(cleaned.allowed_presets).toEqual(["balanced"]);
  });

  it("keeps mem0_oss when present alongside retired engines", () => {
    const cleaned = withoutRetiredEngines({
      ...SAMPLE_POLICY_FIXTURE,
      allowed_engines: ["ninai", "mem0_oss", "card_v2"],
      allowed_presets: ["balanced", "experimental"],
    });
    expect(cleaned.allowed_engines).toEqual(["mem0_oss"]);
    expect(cleaned.allowed_presets).toEqual(["balanced"]);
  });
});

describe("saved memory writer that no longer works", () => {
  const notice = (reason: string) =>
    detectMissingPrerequisites(
      { ...SAMPLE_EFFECTIVE_CONFIG_FIXTURE, unavailable_reasons: [reason] },
      { catalog: CATALOG_FIXTURE },
    )[0];

  it("asks for a writer when none was chosen", () => {
    expect(notice("writer_model_not_chosen")).toMatchObject({
      title: "No memory writer chosen",
      detail: "Pick a memory writer for this agent.",
    });
  });

  it("names the retired writer and changes nothing", () => {
    expect(notice("writer_model_retired:anthropic/claude-sonnet-5.5").detail).toBe(
      "Claude Sonnet 5.5 can't write memories for this agent right now. Pick another writer.",
    );
  });

  it("keeps a saved writer that is now reply-only visible but not pickable", () => {
    const filtered = filterCatalogForPolicy(CATALOG_FIXTURE, SAMPLE_POLICY_FIXTURE, {
      ...SAMPLE_AGENT_CONFIG_FIXTURE,
      writer_model_id: "anthropic/claude-sonnet-5.5",
    });
    expect(filtered.writerModels.find((m) => m.model_id === "anthropic/claude-sonnet-5.5")).toMatchObject({
      selectable: false,
      selectionBlockReason: "Can't write memories",
    });
  });
});

describe("create form helpers", () => {
  it("suggests a preset by language, only if the client has it", () => {
    expect(suggestedPresetForLanguage("ta-en", CATALOG_FIXTURE)).toBe("companion");
    expect(suggestedPresetForLanguage("ta", CATALOG_FIXTURE)).toBe("tamil_specialist");
    expect(suggestedPresetForLanguage("en", CATALOG_FIXTURE)).toBe("balanced");
    expect(suggestedPresetForLanguage("hi", CATALOG_FIXTURE)).toBeNull();
    expect(suggestedPresetForLanguage("en", { ...CATALOG_FIXTURE, presets: [] })).toBeNull();
    expect(suggestedPresetForLanguage("en", { ...CATALOG_FIXTURE, suggested_presets: undefined })).toBeNull();
  });

  it("keeps Create off until all three are chosen, and says what is missing", () => {
    expect(agentCreateReadiness({})).toEqual({
      canCreate: false,
      message: "Choose a memory engine, a memory writer and a reply model.",
    });
    expect(
      agentCreateReadiness({ memory_engine_id: "mem0_oss", memory_writer_model_id: "", reply_model_id: "x" }),
    ).toEqual({ canCreate: false, message: "Choose a memory writer." });
    expect(
      agentCreateReadiness({ memory_engine_id: "mem0_oss", memory_writer_model_id: "w", reply_model_id: "r" }),
    ).toEqual({ canCreate: true, message: null });
  });

  it("lists only allowed models for each picker and disables blocked ones", () => {
    const options = agentPickerOptions(
      {
        ...CATALOG_FIXTURE,
        models: CATALOG_FIXTURE.models.map((m) =>
          m.model_id === "openai/gpt-6-luna" ? { ...m, verification_status: "blocked" as const } : m,
        ),
      },
      { allowed: SAMPLE_POLICY_FIXTURE },
    );
    expect(options.engines).toEqual([{ id: "mem0_oss", name: "Mem0 Native", disabled: false, reason: null }]);
    expect(options.writers.map((o) => o.id)).toEqual([
      "deepseek/deepseek-v4.1-flash-1214",
      "openai/gpt-6-luna",
      "anthropic/claude-haiku-5.5",
    ]);
    expect(options.writers[1]).toMatchObject({ disabled: true, reason: "Not available" });
    expect(options.replyModels[0]).toMatchObject({ disabled: false, reason: null });
    expect(agentPickerOptions({ ...CATALOG_FIXTURE, policy_configured: false })).toEqual({
      engines: [],
      writers: [],
      replyModels: [],
    });
  });

  it("greys out models on a route with no key", () => {
    const options = agentPickerOptions(CATALOG_FIXTURE, {
      effective: {
        ...SAMPLE_EFFECTIVE_CONFIG_FIXTURE,
        reply_model_id: "google/gemini-3.8-flash",
        unavailable_reasons: ["reply:missing_credential:google_byok:anril_managed"],
      },
    });
    expect(options.replyModels.find((o) => o.id === "google/gemini-3.8-flash")).toMatchObject({
      disabled: true,
      reason: "Ask Anril to turn this on",
    });
    expect(options.writers.find((o) => o.id === "google/gemini-3.5-flash-lite")?.disabled).toBe(true);
    expect(options.writers.find((o) => o.id === "openai/gpt-6-luna")?.disabled).toBe(false);
  });

  it("turns each server refusal into one plain sentence", () => {
    const say = (detail: unknown) => createRefusalMessage(detail);
    expect(say({ code: "memory_engine_required" })).toBe("Choose a memory engine.");
    expect(say({ code: "reply_model_required" })).toBe("Choose a reply model.");
    expect(say({ code: "memory_writer_required" })).toBe("Choose a memory writer.");
    expect(
      say({
        code: "memory_writer_not_allowed",
        allowed_writers: [
          { model_id: "a", display_name: "GPT-6 Luna" },
          { model_id: "b", display_name: "Claude Haiku 5.5" },
        ],
      }),
    ).toBe("You can't use that memory writer. Pick one of these: GPT-6 Luna, Claude Haiku 5.5.");
    expect(say({ code: "memory_writer_not_allowed", allowed_writers: [] })).toBe(
      "You can't use that memory writer. Ask Anril to turn one on.",
    );
    expect(say({ code: "something_new", message: "Plain words." })).toBe("Plain words.");
    expect(say("Name is too long")).toBe("Name is too long");
    expect(say(undefined)).toBe("Could not create the agent. Try again.");
    expect(say([{ msg: "x" }])).toBe("Could not create the agent. Try again.");
  });

  it("excludes writer-only models from reply options and reply-only models from writer options", () => {
    const base = CATALOG_FIXTURE.models[0];
    const writerOnly = { ...base, key: "writer-only", model_id: "vendor/writer-only", display_name: "Writer Only", can_reply: false, can_write: true };
    const replyOnly = { ...base, key: "reply-only", model_id: "vendor/reply-only", display_name: "Reply Only", can_reply: true, can_write: false };
    const customCatalog: CatalogPayload = {
      ...CATALOG_FIXTURE,
      policy_configured: true,
      models: [base, writerOnly, replyOnly],
      allowed_reply_models: [base.model_id, writerOnly.model_id, replyOnly.model_id],
      allowed_writer_models: [base.model_id, writerOnly.model_id, replyOnly.model_id],
    };

    const options = agentPickerOptions(customCatalog);
    expect(options.replyModels.map((o) => o.id)).not.toContain("vendor/writer-only");
    expect(options.replyModels.map((o) => o.id)).toContain("vendor/reply-only");
    expect(options.writers.map((o) => o.id)).not.toContain("vendor/reply-only");
    expect(options.writers.map((o) => o.id)).toContain("vendor/writer-only");

    // Also when a dual-capable model is allowed only as a writer in the catalog policy:
    const dualWriterOnlyCatalog: CatalogPayload = {
      ...CATALOG_FIXTURE,
      policy_configured: true,
      models: [base, replyOnly],
      allowed_reply_models: [replyOnly.model_id],
      allowed_writer_models: [base.model_id],
    };
    const dualOptions = agentPickerOptions(dualWriterOnlyCatalog);
    expect(dualOptions.replyModels.map((o) => o.id)).toEqual([replyOnly.model_id]);
    expect(dualOptions.writers.map((o) => o.id)).toEqual([base.model_id]);
  });

  it("greys out models when catalog credential availability marks a provider or route missing", () => {
    const withCreds: CatalogPayload = {
      ...CATALOG_FIXTURE,
      policy_configured: true,
      provider_credentials: { google: false, deepseek: true },
    };
    const options = agentPickerOptions(withCreds);
    const gemini = options.replyModels.find((o) => o.id === "google/gemini-3.8-flash");
    expect(gemini).toMatchObject({ disabled: true, reason: "Ask Anril to turn this on" });
    const geminiWriter = options.writers.find((o) => o.id === "google/gemini-3.5-flash-lite");
    expect(geminiWriter).toMatchObject({ disabled: true, reason: "Ask Anril to turn this on" });
    const deepseek = options.replyModels.find((o) => o.id === "deepseek/deepseek-v4.1-flash-1214");
    expect(deepseek).toMatchObject({ disabled: false, reason: null });

    const withRoutes: CatalogPayload = {
      ...CATALOG_FIXTURE,
      policy_configured: true,
      provider_routes: { google: "direct_google" },
      route_credentials: { direct_google: false, openrouter: true },
      models: CATALOG_FIXTURE.models.map((m) =>
        m.model_id === "openai/gpt-6-luna" ? { ...m, credential_available: false } : m,
      ),
    };
    const routeOpts = agentPickerOptions(withRoutes);
    expect(routeOpts.replyModels.find((o) => o.id === "google/gemini-3.8-flash")).toMatchObject({
      disabled: true,
      reason: "Ask Anril to turn this on",
    });
    expect(routeOpts.writers.find((o) => o.id === "openai/gpt-6-luna")).toMatchObject({
      disabled: true,
      reason: "Ask Anril to turn this on",
    });
  });
});
