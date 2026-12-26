import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  DEFAULT_MEMORY_CATEGORIES,
  DEFAULT_MEMORY_DECAY,
  DEFAULT_RETRIEVAL_CONFIG,
  normalizeMemoryCategories,
  normalizeMemoryDecay,
  normalizeRetrievalConfig,
  patchFromAgentConfig,
  type AgentConfig,
} from "@/lib/agentConfigApi";
import { MemoryRetrievalPanel } from "@/components/agents/MemoryRetrievalPanel";

function baseConfig(overrides: Partial<AgentConfig> = {}): AgentConfig {
  return {
    tenant_id: "t1",
    agent_id: "a1",
    config_version: 1,
    preset_id: "custom",
    preset_version: "2026-12-25.v1",
    memory_enabled: true,
    engine: "mem0_oss",
    reply_model_id: "google/gemini-2.5-flash",
    writer_mode: "single",
    writer_model_id: "google/gemini-2.5-flash-lite",
    specialised_writers: null,
    embedding_model_id: "gemini-embedding-001",
    embedding_dims: 768,
    extraction_timing: { mode: "per_exchange", batch_size: null, inactivity_seconds: null, max_delay_seconds: null },
    language: "ta-en",
    small_talk_enabled: false,
    small_talk_model_id: null,
    reply_fallback_chain: [],
    writer_fallback_chain: [],
    retention_memory_days: null,
    retention_chat_days: null,
    sharing_enabled: false,
    weekly_tidy_enabled: true,
    ...overrides,
  };
}

describe("Phase 4 config normalizers and patchFromAgentConfig", () => {
  it("normalizes missing Phase 4 fields to safe disabled defaults", () => {
    expect(normalizeMemoryCategories(undefined)).toEqual(DEFAULT_MEMORY_CATEGORIES);
    expect(normalizeRetrievalConfig(undefined)).toEqual(DEFAULT_RETRIEVAL_CONFIG);
    expect(normalizeMemoryDecay(undefined)).toEqual(DEFAULT_MEMORY_DECAY);
  });

  it("emits only changed Phase 4 sections in patchFromAgentConfig", () => {
    const orig = baseConfig();
    const draft = baseConfig({
      retrieval_config: { ...DEFAULT_RETRIEVAL_CONFIG, hybrid_enabled: true, max_results: 12 },
    });
    const patch = patchFromAgentConfig(orig, draft);
    expect(patch).toEqual({
      retrieval_config: { ...DEFAULT_RETRIEVAL_CONFIG, hybrid_enabled: true, max_results: 12 },
    });
  });

  it("returns empty patch when Phase 4 sections match defaults", () => {
    const orig = baseConfig();
    const draft = baseConfig({
      memory_categories: { ...DEFAULT_MEMORY_CATEGORIES },
      retrieval_config: { ...DEFAULT_RETRIEVAL_CONFIG },
      memory_decay: { ...DEFAULT_MEMORY_DECAY },
    });
    expect(patchFromAgentConfig(orig, draft)).toEqual({});
  });
});

describe("MemoryRetrievalPanel", () => {
  it("renders categories, retrieval controls, decay controls, and honest Phase 5 locked notice", () => {
    const html = renderToStaticMarkup(
      React.createElement(MemoryRetrievalPanel, {
        categories: { ...DEFAULT_MEMORY_CATEGORIES, enabled: true, custom_categories: ["astrology_chart"] },
        retrieval: { ...DEFAULT_RETRIEVAL_CONFIG, hybrid_enabled: true, latest_valid_only: true },
        decay: { ...DEFAULT_MEMORY_DECAY, enabled: true },
        onCategoriesChange: vi.fn(),
        onRetrievalChange: vi.fn(),
        onDecayChange: vi.fn(),
      }),
    );

    expect(html).toContain("Memory categories");
    expect(html).toContain("astrology_chart");
    expect(html).toContain("Hybrid search");
    expect(html).toContain("Rerank matches");
    expect(html).toContain("Cross-language matching");
    expect(html).toContain("Only return current facts");
    expect(html).toContain("Recency &amp; ranking decay");
    expect(html).toContain("Relationship graph &amp; automatic profiles are locked.");
  });
});
